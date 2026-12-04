"""Generate the package's GitHub social preview as SVG and, if possible, PNG."""

from __future__ import annotations

import shutil
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

from . import config, parity
from .util import KitError, run


def main(root: Path, output: Path) -> int:
    cfg = config.load(root)
    path = root / output
    if path.suffix.lower() != ".svg":
        raise KitError("kit social --out must name an SVG file")
    level = parity.load(root).level if cfg.is_port else ""
    description = textwrap.wrap(cfg.description, width=58)
    name_lines = textwrap.wrap(cfg.name, width=28)
    name_size = min(72, 176 // max(1, len(name_lines)))
    rows = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="640" viewBox="0 0 1280 640">',
        '  <rect width="1280" height="640" fill="#141917"/>',
        '  <path d="M928 0h352v20H928zm292 0h60v420h-60z" fill="#b9e8a4"/>',
        '  <path d="M80 106h60v5H80z" fill="#b9e8a4"/>',
        '  <g font-family="system-ui, -apple-system, BlinkMacSystemFont, sans-serif">',
        '    <text x="80" y="80" fill="#b9e8a4" font-size="29" font-weight="600">bowerbird-si</text>',
    ]
    for index, line in enumerate(name_lines):
        rows.append(f'    <text x="80" y="{200 + index * name_size}" fill="#f3f6ee" '
                    f'font-size="{name_size}" font-weight="700">{escape(line)}</text>')
    desc_top = 250 + max(0, len(name_lines) - 1) * name_size
    line_height = min(40, max(1, (465 - desc_top) // max(1, len(description) - 1)))
    font_size = min(33, line_height)
    for index, line in enumerate(description):
        rows.append(f'    <text x="80" y="{desc_top + index * line_height}" fill="#d0d9ce" '
                    f'font-size="{font_size}">{escape(line)}</text>')
    if level:
        rows.append(f'    <text x="80" y="525" fill="#b9e8a4" font-size="28">PHP parity: {escape(level)}</text>')
    if cfg.laravel:
        rows.append('    <text x="80" y="588" fill="#d0d9ce" font-size="25">'
                    'Community package, not affiliated with Laravel.</text>')
    rows.extend(["  </g>", "</svg>"])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(rows) + "\n")
        print(f"Wrote {path}")
        png = path.with_suffix(".png")
        if converter := shutil.which("rsvg-convert"):
            run([converter, "-o", str(png), str(path)], root)
        elif converter := shutil.which("magick"):
            run([converter, str(path), str(png)], root)
        else:
            print("Install rsvg-convert or ImageMagick, then rerun kit social to generate the GitHub PNG.")
            return 0
        print(f"Wrote {png}")
    except OSError as error:
        raise KitError(f"kit social: {error}") from error
    return 0
