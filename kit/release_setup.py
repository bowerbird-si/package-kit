"""Inspect and install the GitHub settings used by the release workflow."""

from __future__ import annotations

import fnmatch
import http.client
import json
import os
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

from .util import KitError, claim_read_token, run

USER_AGENT = "bowerbird-kit (https://github.com/bowerbird-si/package-kit)"
BRANCH_POLICY = {"protected_branches": False, "custom_branch_policies": True}
TAG_PATTERNS = ["refs/tags/v*", "refs/tags/*/v*", "refs/tags/**/v*"]
TAG_RULESET = {
    "name": "Immutable release tags",
    "target": "tag",
    "enforcement": "active",
    "bypass_actors": [],
    "conditions": {"ref_name": {"include": TAG_PATTERNS, "exclude": []}},
    "rules": [{"type": "update"}, {"type": "deletion"}],
}


CI_CHECK = "kit / kit ci"
GITHUB_ACTIONS_APP = 15368
MAIN_RULESET = {
    "name": "Protected main (package CI)",
    "target": "branch",
    "enforcement": "active",
    "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
    "rules": [
        {"type": "non_fast_forward"},
        {"type": "deletion"},
        {"type": "required_status_checks", "parameters": {
            "strict_required_status_checks_policy": False,
            "required_status_checks": [{"context": CI_CHECK, "integration_id": GITHUB_ACTIONS_APP}],
        }},
    ],
}


RATE_LIMIT_RETRIES = 3
RATE_LIMIT_WAIT = 60
_sleep = time.sleep


class HTTPStatusError(KitError):
    def __init__(self, message, code, rate_limited):
        super().__init__(message)
        self.code = code
        self.rate_limited = rate_limited


def _http_error(method, url, error):
    try:
        message = json.loads(error.read(4096) or b"{}").get("message", "")
    except (ValueError, AttributeError, OSError):
        message = ""
    headers = error.headers or {}
    remaining = headers.get("x-ratelimit-remaining")
    rate_limited = error.code == 429 or (error.code == 403 and (
        remaining == "0" or headers.get("retry-after") is not None or "rate limit" in str(message).lower()))
    wait = None
    if rate_limited:
        try:
            wait = int(headers.get("retry-after") or max(0, int(headers.get("x-ratelimit-reset")) - int(time.time())))
        except (TypeError, ValueError):
            wait = RATE_LIMIT_WAIT
    detail = f": {message}" if message else ""
    if remaining is not None:
        detail += f" (rate limit remaining {remaining})"
    return HTTPStatusError(f"{method} {url}: HTTP {error.code}{detail}", error.code, rate_limited), wait


def request_json(url, *, method="GET", body=None, token=None, gh_fallback=None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    gh_failed = False
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                         method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return json.load(reply) if reply.status != 204 else None
        except urllib.error.HTTPError as error:
            if error.code == 404 and method == "GET":
                return None
            failure, wait = _http_error(method, url, error)
            if failure.rate_limited and method == "GET" and gh_fallback and not gh_failed:
                try:
                    return gh_fallback()
                except (KitError, OSError, ValueError):
                    # Keep anonymous retries and their error when gh cannot make the read.
                    gh_failed = True
            if not failure.rate_limited or method != "GET" or attempt == RATE_LIMIT_RETRIES:
                if failure.rate_limited and gh_failed:
                    raise HTTPStatusError(f"{failure}; install gh if needed and run gh auth login",
                                          failure.code, failure.rate_limited) from error
                raise failure from error
            wait = min(max(wait, 1), RATE_LIMIT_WAIT)
            print(f"{failure}; retrying in {wait}s", flush=True)
            _sleep(wait)
    raise AssertionError("unreachable")


def crate_record(name, version=None):
    path = quote(name, safe="")
    if version is not None:
        path += "/" + quote(version, safe="")
    return request_json(f"https://crates.io/api/v1/crates/{path}")


class GitHub:
    def __init__(self, repo, root, *, public=False, child_env=None):
        self.repo = repo
        self.root = root
        env_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        self.token = None if public else env_token
        # Public reads still send a token when one is available: anonymous requests share a small rate
        # limit per IP address, which hosted runners exhaust.
        self.read_token = (claim_read_token() or env_token) if public else None
        self.public = public
        self.child_env = child_env

    def __call__(self, path, *, method="GET", body=None):
        endpoint = f"repos/{self.repo}" + (f"/{path}" if path else "")
        url = f"https://api.github.com/{endpoint}"
        if self.public and method == "GET" and self.read_token:
            try:
                return request_json(url, method=method, body=body, token=self.read_token)
            except HTTPStatusError as error:
                if error.rate_limited or error.code not in (401, 403):
                    raise
                # The token may lack a permission this public read needs; the data is public anyway.
        if self.public and method == "GET" and not self.read_token:
            return request_json(url, method=method, body=body, token=None,
                                gh_fallback=lambda: self._gh_api(endpoint, method, body, public_fallback=True))
        if self.token or self.public:
            return request_json(url, method=method, body=body, token=self.token)
        return self._gh_api(endpoint, method, body)

    def _gh_api(self, endpoint, method, body, *, public_fallback=False):
        command = ["gh", "api", endpoint, "--method", method]
        if public_fallback:
            command += ["--hostname", "github.com"]
        if body is not None:
            reply = subprocess.run([*command, "--input", "-"], cwd=self.root, input=json.dumps(body),
                                   text=True, capture_output=True, env=self.child_env)
        else:
            reply = run(command, self.root, env=self.child_env, capture=True, check=False,
                        inherit_env=self.child_env is None)
        if reply.returncode:
            if method == "GET" and "(HTTP 404)" in reply.stderr:
                return None
            raise KitError(f"gh api {endpoint}: {reply.stderr.strip()}")
        return json.loads(reply.stdout) if reply.stdout else None

    def download_artifact(self, artifact_id, destination, limit):
        token = self.token
        if not token:
            result = run(["gh", "auth", "token", "--hostname", "github.com"], self.root,
                         env=self.child_env, inherit_env=self.child_env is None, capture=True, check=False)
            if result.returncode or not result.stdout.strip():
                raise KitError("GitHub authentication is required to download release artifacts")
            token = result.stdout.strip()
        endpoint = f"https://api.github.com/repos/{self.repo}/actions/artifacts/{artifact_id}/zip"
        # A newly uploaded artifact may not be visible on the first read.
        for delay in (1, 2, 4, 8, 15, None):
            destination.seek(0)
            destination.truncate()
            request = urllib.request.Request(endpoint, headers={"User-Agent": USER_AGENT})
            # The API redirects to a signed storage URL. Keep the GitHub token on the first request.
            request.add_unredirected_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(request, timeout=30) as reply:
                    remaining = limit
                    while chunk := reply.read(min(64 * 1024, remaining + 1)):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise KitError("GitHub release artifact exceeds the download size limit")
                        destination.write(chunk)
                return
            except urllib.error.HTTPError as error:
                failure = f"could not download GitHub artifact {artifact_id}: HTTP {error.code}"
                if error.code != 404 or delay is None:
                    raise KitError(failure) from error
                error.close()
                print(f"{failure}; retrying in {delay}s", flush=True)
                _sleep(delay)

    def upload_release_asset(self, release_id, path):
        if not self.token:
            raise KitError("GitHub authentication is required to upload release assets")
        url = f"https://uploads.github.com/repos/{self.repo}/releases/{int(release_id)}/assets"
        url += f"?name={quote(path.name, safe='')}"
        with path.open("rb") as file:
            request = urllib.request.Request(url, data=file, method="POST", headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/octet-stream",
                "Content-Length": str(os.fstat(file.fileno()).st_size),
            })
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
            try:
                with urllib.request.urlopen(request, timeout=30):
                    pass
            except urllib.error.HTTPError as error:
                failure, _ = _http_error("POST", url, error)
                raise failure from error

    def pages(self, path, key=None, *, allow_missing_first_page=False):
        separator = "&" if "?" in path else "?"
        for page in range(1, 101):
            result = self(f"{path}{separator}per_page=100&page={page}")
            if result is None:
                if page == 1 and allow_missing_first_page:
                    return
                raise KitError(f"GitHub could not list {path}")
            rows = result[key] if key else result
            yield from rows
            if len(rows) < 100:
                return
        raise KitError(f"too many GitHub API pages for {path}")


ENVIRONMENT = "environments/release"
POLICIES = f"{ENVIRONMENT}/deployment-branch-policies"


def environment_status(api):
    env = api(ENVIRONMENT)
    if env is None:
        return None, None
    policies = (list(api.pages(POLICIES, "branch_policies"))
                if env.get("deployment_branch_policy") == BRANCH_POLICY else None)
    return env, policies


def _support_protected(api, branch):
    """Check both rulesets with admin visibility before accepting a deployment policy."""
    encoded = quote(branch, safe="")
    info = api(f"branches/{encoded}")
    if not info or info.get("name") != branch or info.get("protected") is not True:
        return False
    rules = list(api.pages(f"rules/branches/{encoded}"))
    enforced = set()
    restricted = set()
    for identifier in {rule["ruleset_id"] for rule in rules}:
        settings = api(f"rulesets/{identifier}")
        if not settings or settings.get("enforcement") != "active":
            continue
        actors = settings.get("bypass_actors")
        for rule in rules:
            if rule["ruleset_id"] != identifier:
                continue
            if actors == []:
                if rule["type"] == "required_status_checks" and not any(
                        check.get("context") == CI_CHECK and check.get("integration_id") == GITHUB_ACTIONS_APP
                        for check in rule["parameters"]["required_status_checks"]):
                    continue
                enforced.add(rule["type"])
            elif actors and all(actor["actor_type"] == "RepositoryRole" and actor["actor_id"] == 5
                                for actor in actors):
                restricted.add(rule["type"])
    return ({"non_fast_forward", "deletion", "required_status_checks"} <= enforced
            and {"creation", "update"} <= restricted)


def _allowed_branch(api, policy):
    from .release import SUPPORT_BRANCH
    name = policy["name"]
    return policy.get("type") == "branch" and (
        name == "main" or bool(SUPPORT_BRANCH.fullmatch(name) and _support_protected(api, name)))


def _allowed_policies(api, policies):
    return (any(p["name"] == "main" for p in policies or [])
            and all(_allowed_branch(api, p) for p in policies))


def has_reviewers(env):
    return any(rule["type"] == "required_reviewers" for rule in env.get("protection_rules", []))


def require_environment(api):
    env, policies = environment_status(api)
    if not env or not _allowed_policies(api, policies):
        raise KitError("the release environment must allow only main and protected support branches; run kit release --setup")
    if has_reviewers(env):
        raise KitError("the release environment has required reviewers; run kit release --setup")


def gh_json(repo, path, method, body):
    return f"printf '%s' {shlex.quote(json.dumps(body, separators=(',', ':')))} | " + shlex.join(
        ["gh", "api", "--method", method, f"repos/{repo}/{path}", "--input", "-"])


def report_environment(api, apply):
    env, policies = environment_status(api)
    if env is None:
        print("Missing GitHub environment: release.")
    if policies is None:
        put = {"deployment_branch_policy": BRANCH_POLICY}
        if apply and env is None:
            api(ENVIRONMENT, method="PUT", body=put)
            policies = []
        else:
            print("Set the release environment to selected branches and tags.")
            print("  " + gh_json(api.repo, ENVIRONMENT, "PUT", put))
    if not _allowed_policies(api, policies):
        print("Restrict deployments to main and protected support branches.")
        for policy in policies or []:
            if not _allowed_branch(api, policy):
                print(f"  gh api --method DELETE repos/{api.repo}/{POLICIES}/{policy['id']}")
        if not any((policy["name"], policy.get("type")) == ("main", "branch") for policy in policies or []):
            body = {"name": "main", "type": "branch"}
            if apply and policies is not None:
                api(POLICIES, method="POST", body=body)
            else:
                print("  " + gh_json(api.repo, POLICIES, "POST", body))
    if apply:
        env, policies = environment_status(api)
    if env and has_reviewers(env):
        print("Remove required reviewers from the release environment.")
        return False
    if not _allowed_policies(api, policies):
        return False
    print("GitHub environment: release allows " + ", ".join(p["name"] for p in policies) + ".")
    return True


def report_ruleset(api, apply):
    found = False
    for summary in api.pages("rulesets?includes_parents=true"):
        if (summary["target"], summary["enforcement"]) != ("tag", "active"):
            continue
        ruleset = api(f"rulesets/{summary['id']}")
        if not ruleset or ruleset.get("bypass_actors") != []:
            continue
        refs = ruleset.get("conditions", {}).get("ref_name", {})
        types = {rule["type"] for rule in ruleset["rules"]}
        if not refs.get("exclude") and (set(TAG_PATTERNS) <= set(refs.get("include", []))
                                       or "~ALL" in refs.get("include", [])) and {"update", "deletion"} <= types:
            found = True
            print("GitHub tag ruleset: release tags are immutable.")
            break
    else:
        print("Missing active release tag ruleset denying updates and deletions without bypass.")
        if apply:
            api("rulesets", method="POST", body=TAG_RULESET)
            found = True
            print("Created the immutable release tag ruleset.")
        else:
            print("  " + gh_json(api.repo, "rulesets", "POST", TAG_RULESET))
    print("GitHub's built-in Actions token cannot bypass a creation rule. Restricting tag creation to "
          "automation requires an installed release GitHub App and a separate creation ruleset.")
    return found


def _main_status(api):
    repository = api("")
    if not repository or not repository.get("permissions", {}).get("admin"):
        raise KitError("Repository admin access is required to establish all main bypass settings.")
    rules = list(api.pages("rules/branches/main"))
    classic = api("branches/main/protection")
    reviews = [rule.get("parameters", {}) for rule in rules if rule["type"] == "pull_request"]
    checks = [check for rule in rules if rule["type"] == "required_status_checks"
              for check in rule["parameters"]["required_status_checks"]]
    no_force = any(rule["type"] == "non_fast_forward" for rule in rules)
    no_delete = any(rule["type"] == "deletion" for rule in rules)
    bypass = []
    for identifier in sorted({rule["ruleset_id"] for rule in rules}):
        rule = api(f"rulesets/{identifier}")
        if rule is None or rule.get("bypass_actors") is None:
            raise KitError(f"Cannot establish bypass actors for active main ruleset {identifier}.")
        bypass.extend(f"ruleset {identifier} {actor['actor_type']} (ID {actor.get('actor_id')}, "
                      f"{actor.get('bypass_mode')})" for actor in rule["bypass_actors"])
    if classic is not None:
        if not classic.get("enforce_admins", {}).get("enabled"):
            bypass.append("classic branch protection administrator bypass")
        classic_reviews = classic.get("required_pull_request_reviews")
        if classic_reviews:
            reviews.append({
                "required_approving_review_count": classic_reviews.get("required_approving_review_count", 0),
                "dismiss_stale_reviews_on_push": classic_reviews.get("dismiss_stale_reviews"),
                "require_last_push_approval": classic_reviews.get("require_last_push_approval"),
            })
            for kind, actors in classic_reviews.get("bypass_pull_request_allowances", {}).items():
                bypass.extend(f"classic PR bypass ({kind}, ID {actor.get('id')})" for actor in actors)
        status = classic.get("required_status_checks") or {}
        checks.extend(dict(check, integration_id=check.get("app_id")) for check in status.get("checks", []))
        checks.extend({"context": name} for name in status.get("contexts", [])
                      if not any(check["context"] == name for check in checks))
        no_force |= classic.get("allow_force_pushes", {}).get("enabled") is False
        no_delete |= classic.get("allow_deletions", {}).get("enabled") is False
    return reviews, checks, no_force, no_delete, bypass


def report_main(api, apply):
    def inspect():
        reviews, checks, no_force, no_delete, bypass = _main_status(api)
        approvals = max((review.get("required_approving_review_count", 0) for review in reviews), default=0)
        fresh = any(review.get("dismiss_stale_reviews_on_push") or review.get("require_last_push_approval")
                    for review in reviews)
        ci = any(check["context"] == CI_CHECK and check.get("integration_id") == GITHUB_ACTIONS_APP
                 for check in checks)
        print(f"main PR required: {bool(reviews)}. Approving reviews: {approvals}. "
              f"Stale reviews dismissed or last push approval required: {fresh}.")
        print("main required checks: " + (", ".join(sorted({
            f"{check['context']} (app {check.get('integration_id')})" for check in checks})) or "none"))
        print(f"main force pushes blocked: {no_force}. Deletion blocked: {no_delete}.")
        print("main bypass actors: " + (", ".join(bypass) or "none"))
        if reviews:
            print("A required PR rule can block direct fast-forward pushes to main.")
        return reviews, ci, no_force, no_delete, bypass, fresh

    reviews, ci, no_force, no_delete, bypass, fresh = inspect()
    if ci and not bypass and no_force and no_delete and (not reviews or fresh):
        return True
    if bypass or reviews:
        print("Review the existing main protection settings in GitHub before applying the default.")
    elif apply:
        api("rulesets", method="POST", body=MAIN_RULESET)
        reviews, ci, no_force, no_delete, bypass, _ = inspect()
        return ci and no_force and no_delete and not bypass and not reviews
    else:
        print("  " + gh_json(api.repo, "rulesets", "POST", MAIN_RULESET))
    return False


def report_immutable_releases(api):
    try:
        record = api("immutable-releases")
    except KitError:
        print("GitHub immutable releases: status unavailable through the API.")
    else:
        print("GitHub immutable releases: " + ("enabled." if record and record.get("enabled")
                                               else "disabled or unavailable."))


def report_image_visibility(root, repo):
    """Check anonymous tag listing without using any configured GitHub credential."""
    from .app_release import _registry_request
    from .stats import latest_release

    image = f"ghcr.io/{repo}"
    params = urlencode({"scope": f"repository:{repo}:pull", "service": "ghcr.io"})
    try:
        auth = json.loads(_registry_request(f"https://ghcr.io/token?{params}", None, accept="application/json"))
        token = auth.get("token") if isinstance(auth, dict) else None
        if not isinstance(token, str) or not token:
            raise ValueError("missing anonymous pull token")
        listing = json.loads(_registry_request(f"https://ghcr.io/v2/{repo}/tags/list",
                                               f"Bearer {token}", accept="application/json"))
        if not isinstance(listing, dict) or not isinstance(listing.get("tags"), list):
            raise ValueError("missing tag list")
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in (401, 403, 404):
            print(f"GHCR image {image}: not public yet or not pushed yet.")
            print(f"  After the first release, an organisation owner sets {image} to public "
                  "and links it to the repository in the package settings.")
            return latest_release(root) is None
        print(f"GHCR image {image}: visibility check unavailable (HTTP {error.code}).")
    except (OSError, http.client.HTTPException, ValueError):
        print(f"GHCR image {image}: visibility check unavailable.")
    else:
        print(f"GHCR image {image}: public (tags listed).")
    return True


USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^'\"\s#]+)", re.M)
GITHUB_OWNED = ("actions/", "github/")


KIT_WORKFLOW_RE = re.compile(r"bowerbird-si/package-kit/(\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml)@([0-9a-f]{40})")
LOCAL_WORKFLOW_RE = re.compile(r"\./(\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml)")


def _kit_workflow(path, sha):
    """The kit's reusable workflow at exactly the pinned commit, or None when it can't be read."""
    from .util import KIT_ROOT, git
    try:
        return git(["show", f"{sha}:{path}"], KIT_ROOT)
    except (KitError, FileNotFoundError):
        return None


def workflow_actions(root, unverified=None):
    """Every external action and reusable workflow the package's workflows use, as owner/repo[/path]@ref.

    Actions inside the kit's reusable workflows count too: GitHub checks them against the caller's
    allowlist. They are read at the pinned commit; a workflow that can't be read there is added to
    `unverified` instead of being guessed from another revision.
    """
    found = set()
    workflows = root / ".github" / "workflows"
    queue = [(path.read_text(), None) for path in sorted(workflows.glob("*.y*ml"))] if workflows.is_dir() else []
    seen = set()
    while queue:
        text, kit_sha = queue.pop()
        for ref in USES_RE.findall(text):
            if ref.startswith("docker://"):
                continue
            if match := KIT_WORKFLOW_RE.fullmatch(ref):
                found.add(ref)
                path, sha = match.groups()
            elif kit_sha and (match := LOCAL_WORKFLOW_RE.fullmatch(ref)):
                path, sha = match.group(1), kit_sha  # resolved in the kit repository at the same commit
            elif ref.startswith("./"):
                continue  # the package's own workflows are scanned directly
            else:
                found.add(ref)
                continue
            if (sha, path) in seen:
                continue
            seen.add((sha, path))
            nested = _kit_workflow(path, sha)
            if nested is None:
                if unverified is not None:
                    unverified.append(f"bowerbird-si/package-kit/{path}@{sha}")
                continue
            queue.append((nested, sha))
    return sorted(found)


def _allowed(ref, policy, owner):
    target = ref.split("@", 1)[0]
    if target.split("/", 1)[0] == owner:
        return True  # the organisation's own repositories (the kit's reusable workflow)
    if policy.get("github_owned_allowed") and target.startswith(GITHUB_OWNED):
        return True
    return any(fnmatch.fnmatchcase(ref, pattern) or fnmatch.fnmatchcase(target, pattern)
               for pattern in policy.get("patterns_allowed", []))


def report_actions(api, root, repo):
    """Every action the workflows use is allowed to run: report the exact lines an org admin must add."""
    try:
        permissions = api("actions/permissions")
    except KitError as error:
        print(f"GitHub Actions permissions: unavailable ({error}).")
        return False
    if not permissions or not permissions.get("enabled", True):
        print("GitHub Actions: disabled for this repository.")
        return False
    if permissions.get("allowed_actions") == "all":
        print("GitHub Actions: all actions allowed.")
        return True
    if permissions.get("allowed_actions") == "local_only":
        policy = {"github_owned_allowed": False, "patterns_allowed": []}
    else:
        try:
            policy = api("actions/permissions/selected-actions") or {}
        except KitError as error:
            print(f"GitHub Actions allowlist: unavailable ({error}).")
            return False
    owner = repo.split("/", 1)[0]
    unverified = []
    blocked = [ref for ref in workflow_actions(root, unverified) if not _allowed(ref, policy, owner)]
    for ref in unverified:
        print(f"GitHub Actions allowlist: could not read {ref} at its pinned commit, so the actions it uses "
              "are unchecked. Run setup from a kit checkout that has that commit (scripts/kit fetches it).")
    if not blocked and not unverified:
        print("GitHub Actions allowlist: every action the workflows use is allowed.")
        return True
    if blocked:
        print("GitHub Actions allowlist: these actions are not allowed, so each workflow that uses one fails at "
              "startup. An administrator of the effective policy (the repository's, or the organisation's under "
              f"Settings > Actions > General for {owner}) adds each line:")
        for ref in blocked:
            print(f"  {ref}")
    return False


BOOTSTRAP_COMMAND = (
    'python3 -I "$KIT_DIR/bin/kit" --root "$PACKAGE_DIR" release bootstrap '
    '--version "$VERSION" --run-id "$RUN_ID" --token-file "$TOKEN_FILE"'
)


def first_publish(crates, *, crate_name=None):
    print("First publish requires a crates.io API token: " + ", ".join(crates))
    print("  Dispatch the release from main. The workflow claims the verified tag before uploading.")
    print("  Create a short-lived publish-new token scoped to the new crate names and save it in a mode-0600 file.")
    print("  Use absolute paths and run outside the package with KIT_HOME unset.")
    print("  Set KIT_PIN to the [kit] commit in kit.toml at the dispatched commit.")
    print('  KIT_DIR=$(mktemp -d)')
    print('  git clone --no-checkout https://github.com/bowerbird-si/package-kit.git "$KIT_DIR" &&')
    print('  git -C "$KIT_DIR" checkout --detach "$KIT_PIN" &&')
    selector = f" --crate {crate_name}" if crate_name else ""
    print('  [ "$(git -C "$KIT_DIR" rev-parse HEAD)" = "$KIT_PIN" ] && ' + BOOTSTRAP_COMMAND + selector)
    print("  See https://crates.io/docs/trusted-publishing")


def after_bootstrap(repo, crates):
    if crates:
        print("Configure each new crate's trusted publisher: " + ", ".join(crates))
    else:
        print("Confirm the trusted publisher of every crate bootstrapped for this release.")
    print(f"  Repository: {repo}. Workflow: release.yml. Environment: release.")
    print("  Enable Trusted Publishing Only, revoke the bootstrap token and re-run the failed upload job.")


def setup(root, repo, crates, apply, *, image=False):
    api = GitHub(repo, root)
    environment_ok = report_environment(api, apply)
    ruleset_ok = report_ruleset(api, apply)
    try:
        main_ok = report_main(api, apply)
    except KitError as error:
        print(f"GitHub main protection could not be established: {error}")
        main_ok = False
    report_immutable_releases(api)
    actions_ok = report_actions(api, root, repo)
    missing = []
    for name in crates:
        if crate_record(name) is None:
            missing.append(name)
        else:
            print(f"{name}: confirm the trusted publisher for {repo}, release.yml, environment release "
                  "(the public crates.io API does not expose this configuration).")
    if missing:
        first_publish(missing)
    image_ok = not image or report_image_visibility(root, repo)
    complete = environment_ok and ruleset_ok and main_ok and actions_ok and image_ok
    if not complete:
        print("Release setup incomplete.")
    return int(not complete)
