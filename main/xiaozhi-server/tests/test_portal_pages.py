"""The portal's static pages: nothing secret is kept, and the grouped fields type well."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[1] / "core/portal/static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "portal.js").read_text(encoding="utf-8")


def test_no_storage_log_or_inline_code():
    assert re.findall(r"localStorage\.?\w*\([^)]*\)", JS) == ["localStorage.setItem(CODE, value)", "localStorage.getItem(CODE)"]  # only the family code
    assert JS.count("localStorage") == 2 and JS.count("keptCode(") == 3
    for word in ("sessionStorage", "indexedDB", "console.", "innerHTML", "document.cookie", ".style"):
        assert word not in JS, word
    assert not re.search(r"\son\w+=|\sstyle=|<style|https?://", HTML)
    assert re.findall(r"<script[^>]*>", HTML) == ['<script defer src="/portal/static/portal.js">']


def test_every_element_the_script_uses_exists():
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    assert set(re.findall(r'\bel\("([^"]+)"\)', JS)) <= ids


SCRIPT = r"""
const assert = require("assert"), source = require("fs").readFileSync(process.argv[1], "utf8");
const part = source.slice(source.indexOf("const digits ="), source.indexOf("function secretForm("));
const document = {};
const {grouped, secrets} = new Function("document", part + "return {grouped, secrets};")(document);
function field(name) {
  const input = {value: "", selectionStart: 0, on: {}, addEventListener(type, fn) { this.on[type] = fn; },
    setSelectionRange(at) { this.selectionStart = at; }};
  document.activeElement = input;
  grouped(input, secrets[name]);
  // What a browser does: it changes the value and the caret, then tells the page.
  const edit = (from, to, text, inputType) => {
    input.value = input.value.slice(0, from) + text + input.value.slice(to);
    input.selectionStart = from + text.length;
    input.on.input({inputType});
    return [input.value, input.selectionStart];
  };
  return {
    type: text => [...text].map(c => edit(input.selectionStart, input.selectionStart, c, "insertText")).pop(),
    paste: text => edit(0, input.value.length, text, "insertFromPaste"),
    back: () => edit(input.selectionStart - 1, input.selectionStart, "", "deleteContentBackward"),
    forward: () => edit(input.selectionStart, input.selectionStart + 1, "", "deleteContentForward"),
    at: n => { input.selectionStart = n; }
  };
}
const number = field("number");
assert.deepEqual(number.type("4783"), ["47 83", 5]);
assert.deepEqual(number.type("1"), ["47 83", 5]);
number.at(3);
assert.deepEqual(number.back(), ["48 3", 1]);
assert.deepEqual(number.type("7"), ["47 83", 2]);
number.at(2);
assert.deepEqual(number.forward(), ["47 3", 2]);
assert.deepEqual(number.paste("47, 83."), ["47 83", 5]);
for (let i = 0; i < 3; i++) number.back();
assert.deepEqual(number.back(), ["", 0]);
const code = field("code");
assert.deepEqual(code.type("k7m2 qx9r"), ["K7M2-QX9R", 9]);
assert.deepEqual(code.paste(" k7m2 - qx9r "), ["K7M2-QX9R", 9]);
const pin = field("pin");
assert.deepEqual(pin.type("12 34a56"), ["123456", 6]);
"""


def test_grouped_typing():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, "-e", SCRIPT, str(STATIC / "portal.js")], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
