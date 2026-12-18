"""Run a page's inline scripts in Node with stub browser objects, to catch script errors
(such as using a name before it is defined) that stop a page working. No network is used."""

import json
import re
import shutil
import subprocess

STUBS = r"""
const handler = {get: (t, k) => k === Symbol.toPrimitive ? () => '' : (k === 'then' ? undefined : proxy)};
const proxy = new Proxy(function () {}, {...handler, apply: () => proxy, construct: () => proxy});
globalThis.L = proxy;
globalThis.document = proxy;
globalThis.window = {location: {search: ''}, matchMedia: () => ({matches: false, addEventListener() {}})};
globalThis.localStorage = {getItem: () => null, setItem() {}};
globalThis.URLSearchParams = URLSearchParams;
globalThis.fetch = () => Promise.resolve({json: () => Promise.resolve(globalThis.__DATA__)});
process.on('unhandledRejection', e => { console.error(e && e.stack || e); process.exit(1); });
"""

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


def node_available():
    return shutil.which("node") is not None


def run_inline_scripts(html, fetch_data=None):
    """Return (ok, stderr) after running every inline <script> of html in order."""
    code = STUBS + f"globalThis.__DATA__ = {json.dumps(fetch_data or {})};\n"
    code += "\n;\n".join(INLINE_SCRIPT.findall(html))
    result = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    return result.returncode == 0, result.stderr
