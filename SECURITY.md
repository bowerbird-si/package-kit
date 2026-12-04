# Security policy

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub's private vulnerability reporting: open the
affected repository, go to the **Security** tab and choose **Report a vulnerability**. Don't open a
public issue, pull request or discussion.

Include what you can: the package and version, the impact, a reproduction or proof of concept, and any
suggested fix.

## What to expect

- We acknowledge a report within **3 working days**.
- We confirm or rule out the issue and share a plan within **10 working days**.
- We fix confirmed issues in the supported versions, publish a GitHub security advisory with credit to
  the reporter (unless you prefer not to be named), and request a CVE where appropriate.
- When a PHP package has both a Rust and a Go port here, we check both before publishing.

## Supported versions

A package's own `SECURITY.md` lists its supported release lines and the date each one's support ends.
Where it doesn't, the rule is:

- the latest minor release gets all fixes;
- when a new framework minor forces a new package minor, the previous package minor gets security fixes
  for three months.

## Scope

Vulnerabilities in our packages. Problems in Laravel for Rust, Laravel for Go or an upstream PHP package
belong to those projects; we're happy to help route them.
