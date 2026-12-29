"""How the chat finds the Python in an answer: only that gets a "Run in the browser" button. Needs Node.js."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "frontend-react" / "src" / "features" / "sandbox" / "codeBlocks.js"
CASES = [
    ("Hi\n```python\nprint(1)\n```\nmid\n```js\nlet a\n```\nend",
     [["text", None, "Hi"], ["code", True, "print(1)"], ["text", None, "mid"], ["code", False, "let a"], ["text", None, "end"]]),
    ("```\nimport os\nprint(1)\n```", [["code", True, "import os\nprint(1)"]]),
    ('"""doc"""\ndef f(a):\n    return a', [["code", True, '"""doc"""\ndef f(a):\n    return a']]),
    ("x = {\n 'a': 1}\nprint(x)", [["code", True, "x = {\n 'a': 1}\nprint(x)"]]),
    *[(text, [["text", None, text]]) for text in [
        "Import taxes are high. from me", "# Notes\n\nimport the file\nfor example:", "import java.util.*;\nclass A {\n}",
        "import React from 'react'\nconst a = 1", "#include <x.h>\nint main() {", "```python\nstill open",
    ]],
    ("", []),
]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_python_is_found_in_answers():
    script = (f"import {{ splitAnswer }} from {json.dumps(MODULE.as_uri())};"
              f"const answers = {json.dumps([text for text, _ in CASES])};"
              "console.log(JSON.stringify(answers.map((a) => splitAnswer(a).map((p) => [p.type, p.python ?? null, p.text]))));")
    done = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [parts for _, parts in CASES]
