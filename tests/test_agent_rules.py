"""
What the agent's model-free rules do today, pinned before the module is rewritten.

These tests describe behaviour, good or bad. A line marked `# known bug:` pins a result that looks wrong:
change it only on purpose, together with the test.
"""
import base64
import os

import pytest

from backend.agent import SovereignAgent
from backend.router import TaskRouter


@pytest.fixture
def agent(tmp_path):
    # The real constructor builds the graphs; none of these rules need them.
    agent = SovereignAgent.__new__(SovereignAgent)
    agent.workspace_base = str(tmp_path / "workspace")
    return agent


# ------------------------------------------------------------- file types

@pytest.mark.parametrize("path, expected", [
    ("a.png", True), ("a.jpg", True), ("a.jpeg", True), ("a.webp", True), ("a.bmp", True), ("a.gif", True),
    ("/some/dir.x/PHOTO.JPG", True),
    ("a.png.txt", False), ("a.txt", False), ("a.pdf", False), ("a.py", False), ("png", False),
    ("a.svg", False), ("a.tiff", False),
    (".png", False),  # a dotfile has no extension
    ("a.png ", False),
    ("", False), (None, False),
])
def test_is_image_file(agent, path, expected):
    assert agent.is_image_file(path) is expected


@pytest.mark.parametrize("path, language", [
    ("a.py", "python"), ("a.java", "java"), ("a.js", "javascript"), ("a.mjs", "javascript"), ("a.c", "c"),
    ("a.cpp", "cpp"), ("a.cc", "cpp"), ("a.cxx", "cpp"),
    ("/some/dir.x/MAIN.PY", "python"), ("a.test.js", "javascript"),
    ("a.py.txt", ""), ("a.ts", ""), ("a.h", ""), ("a.hpp", ""), ("a.html", ""), ("a.sh", ""), ("a.png", ""),
    ("py", ""), (".py", ""), ("", ""), (None, ""),
])
def test_code_files_and_their_language(agent, path, language):
    assert agent.get_file_language(path) == language
    assert agent.is_code_file(path) is bool(language)


# ------------------------------------------------------------- images for the model

@pytest.mark.parametrize("name, mime", [
    ("a.png", "image/png"), ("a.jpg", "image/jpeg"), ("a.jpeg", "image/jpeg"), ("a.gif", "image/gif"),
    ("no_extension", "image/png"), ("a.zzunknown", "image/png"),  # unknown types are called PNG
    ("a.html", "text/html"),  # known bug: a file that is not an image is encoded without complaint
])
def test_encode_image_makes_a_data_url(agent, tmp_path, name, mime):
    content = b"\x89PNG\x00\xff any bytes"
    (tmp_path / name).write_bytes(content)
    assert agent._encode_image(str(tmp_path / name)) == f"data:{mime};base64," + base64.b64encode(content).decode()


def test_encode_image_of_an_empty_file(agent, tmp_path):
    (tmp_path / "a.png").write_bytes(b"")
    assert agent._encode_image(str(tmp_path / "a.png")) == "data:image/png;base64,"


def test_encode_image_failures(agent, tmp_path):
    missing = str(tmp_path / "missing.png")
    with pytest.raises(FileNotFoundError) as error:
        agent._encode_image(missing)
    assert str(error.value) == f"Image file not found: {missing}"
    with pytest.raises(OSError):  # a folder: PermissionError on Windows, IsADirectoryError on Linux
        agent._encode_image(str(tmp_path))


# ------------------------------------------------------------- cleaning model output

@pytest.mark.parametrize("text, expected", [
    (None, ""), ("", ""), ("  \n ", ""),
    ("  print(1)\n", "print(1)"),
    *[(f"```{tag}\nx = 1\n```", "x = 1")
      for tag in ("", "python", "py", "java", "javascript", "js", "cpp", "c++", "c", "PYTHON", "Java")],
    ("```python  \r\n\n  x = 1\n\n```", "x = 1"),
    ("Here it is:\n```python\nx = 1\n```\nEnjoy!", "x = 1"),
    ("```python\nfirst\n```\nand\n```python\nsecond\n```", "first"),  # only the first block counts
    ("```\n```", ""),
    ("use `x` here", "use `x` here"),
    ("```x = 1```", "```x = 1```"),  # no line break after the fence: not a block
    # known bug: a block with any other language tag keeps its fences
    ("```json\n{}\n```", "```json\n{}\n```"),
    ("```python3\nx\n```", "```python3\nx\n```"),
    ("``` python\nx\n```", "``` python\nx\n```"),
    # known bug: after an unknown tag, the closing fence is taken for an opening one, so the prose between two
    # blocks is returned as the code
    ("```bash\nls\n```\nthen run\n```python\nx = 1\n```", "then run"),
    # known bug: a block that was cut off before its closing fence keeps the opening fence
    ("```python\nx = 1", "```python\nx = 1"),
    # known bug: the first line loses its indentation, the others keep theirs
    ("```python\n    a\n    b\n```", "a\n    b"),
    ("    a\n    b", "a\n    b"),
    # known bug: code that itself contains three backticks is cut there
    ("```python\ns = '```'\nt = 1\n```", "s = '"),
])
def test_clean_code(agent, text, expected):
    assert agent._clean_code(text) == expected


FALLBACK = {"fallback": True}


@pytest.mark.parametrize("text, expected", [
    ('{"a": 1}', {"a": 1}),
    ('  {"a": {"b": [1, null]}}\n', {"a": {"b": [1, None]}}),
    ('```\n{"a": 1}\n```', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Sure! {"a": 1} Hope it helps.', {"a": 1}),
    ('Rows: [{"a": 1}] done', {"a": 1}),  # only the outermost braces are looked at
    # known bug: valid JSON that is not an object is returned as it is, although callers need a dict
    ("[1, 2]", [1, 2]), ("5", 5), ('"text"', "text"), ("null", None), ("true", True),
])
def test_extract_json(agent, text, expected):
    assert agent._extract_json(text, FALLBACK) == expected


@pytest.mark.parametrize("text", [
    None, "", "no json here", "{", "}", "} {", "{'a': 1}", '{"a": 1,}', '{"a": 1',
    '{"a": 1} and {"b": 2}',  # known bug: two objects are read as one broken object
    '{"a": "line one\nline two"}',  # known bug: a raw line break inside a string loses the whole answer
])
def test_extract_json_falls_back(agent, text):
    assert agent._extract_json(text, FALLBACK) is FALLBACK


@pytest.mark.parametrize("text, expected", [
    ("Plain answer", "Plain answer"),
    ("  padded \n", "padded"),
    (None, ""), ("", ""),
    ("<think>notes</think>\n\nFour.", "Four."),
    ("<think>two\nlines</think>Four.", "Four."),
    ("A<think>1</think>B<think>2</think>C", "ABC"),
    ("<think>half", ""),
    ("Four.<think>half", "Four."),
    ("<think>1</think>Four. <think>half", "Four."),
    ("<think></think>Four.", "Four."),
    ("5 < 6 > 4", "5 < 6 > 4"),
    # known bug: reasoning without its opening tag, with nesting or in other spellings is shown to the reader
    ("notes</think>Four.", "notes</think>Four."),
    ("<think>a<think>b</think>c</think>Four.", "c</think>Four."),
    ("<THINK>notes</THINK>Four.", "<THINK>notes</THINK>Four."),
    ("<thinking>notes</thinking>Four.", "<thinking>notes</thinking>Four."),
])
def test_strip_thinking(agent, text, expected):
    assert SovereignAgent.strip_thinking(text) == expected  # works without an instance
    assert agent.strip_thinking(text) == expected


# ------------------------------------------------------------- what the user asks for

@pytest.mark.parametrize("prompt, expected", [
    *[(f"please {phrase} now", "word") for phrase in (
        "word document", "word report", "create a word", "generate a word", "docx", ".docx", "microsoft word")],
    *[(f"please {phrase} now", "powerpoint") for phrase in (
        "powerpoint", "power point", "presentation", "pptx", ".pptx", "create slides", "generate slides",
        "make slides")],
    *[(f"please {phrase} now", "csv") for phrase in (
        "csv", ".csv", "generate csv", "create csv", "build a csv", "export table")],
    ("Make a POWERPOINT", "powerpoint"), ("Export Table please", "csv"), ("a Word Document", "word"),
    # Several kinds in one prompt: PowerPoint, then CSV, then Word, wherever they stand
    ("a word document, a csv and a powerpoint", "powerpoint"),
    ("a word document from this csv", "csv"),
    ("a word document and a presentation", "powerpoint"),
    ("a csv and a presentation", "powerpoint"),
    ("", ""), ("hello", ""), ("in a word, no", ""), ("make some slides", ""), ("create a pdf", ""),
    ("make an excel sheet", ""), ("a table", ""),
    # known bug: words are found inside other words, and questions about a file count as "make one"
    ("explain the representation of numbers", "powerpoint"),
    ("what is the presentation layer?", "powerpoint"),
    ("set a password document policy", "word"),
    ("create a wordpress site", "word"),
    ("why does my csv parser fail?", "csv"),
    ("Write Python that reads sales.csv and prints the total", ""), ("total of sales.csv with pandas?", ""),
    ("implement a CSV reader", ""), ("a powerpoint about pandas", "powerpoint"),
    ("a csv of python versions", "csv"),
    ("summarise notes.docx", "word"),
])
def test_artifact_intent_and_its_route(agent, prompt, expected):
    assert agent.detect_artifact_intent(prompt) == expected
    assert agent.should_generate_artifact({"prompt": prompt}) == ("artifact" if expected else "normal")


@pytest.mark.parametrize("prompt, expected", [
    *[(f"please {phrase} now", True) for phrase in (
        "write code", "generate code", "create code",
        "write a program", "create a program", "generate a program",
        "write python", "write java", "write javascript", "write c++", "write cpp", "write c code",
        "give me code", "provide code", "implement", "solve this problem",
        "debug this code", "fix this code", "refactor this code", "write a script", "create a script")],
    ("WRITE A PROGRAM", True),
    ("", False), ("hello", False), ("explain this code", False), ("generate a script", False), ("write c", False),
    # known bug: one word between the verb and the noun hides the request
    ("write a python program", False), ("write some code", False), ("write the code", False),
    ("fix my code", False), ("create a java program", False),
    # known bug: "implement" is found in ordinary sentences
    ("summarise the implementation of the policy", True),
])
def test_is_code_request(agent, prompt, expected):
    assert agent.is_code_request(prompt) is expected


@pytest.mark.parametrize("prompt, expected", [
    *[(f"please {phrase} now", True) for phrase in (
        "execute this code", "execute the code", "run this code", "run the code", "compile and run",
        "compile this code", "test this code", "run this program", "execute this program")],
    ("RUN THIS CODE", True),
    ("", False), ("write code", False), ("compile the code", False),
    # known bug: these ask for a run too
    ("run it", False), ("run my code", False), ("run this script", False), ("run the program", False),
    ("execute the program", False), ("test the code", False),
    ("do not run this code", True),  # known bug: "do not" is ignored
])
def test_is_execution_request(agent, prompt, expected):
    assert agent.is_execution_request(prompt) is expected


# ------------------------------------------------------------- language detection

@pytest.mark.parametrize("prompt, code, path, expected", [
    # An uploaded code file wins over everything
    ("in python", "print(1)", "Main.java", "java"),
    ("in java", "System.out.println(1)", "a.CC", "cpp"),
    ("in python", "print(1)", "a.mjs", "javascript"),
    # Any other file is ignored
    ("in java", "", "notes.txt", "java"),
    ("in java", "print(1)", "a.png", "python"),

    # The code decides before the prompt does
    ("in python", "public static void main", None, "java"),
    ("in python", "PUBLIC STATIC VOID MAIN", None, "java"),
    ("in python", "System.out.println(1);", None, "java"),
    ("in python", "class A { static void main(String[] a) {} }", None, "java"),
    ("in python", "static void main() {}", None, "python"),  # no class: not Java
    ("in c++", "class A {}", None, "cpp"),  # a class alone says nothing
    ("in python", "Class A { static void main() {} }", None, "python"),  # `class` must be lower case
    ("in java", "console.log(1)", None, "javascript"),
    ("in java", "Console.Log(1)", None, "javascript"),
    ("in java", "const fs = require('fs')", None, "javascript"),
    ("in java", "process.stdout.write('x')", None, "javascript"),
    ("in java", "#include <iostream>", None, "cpp"),
    ("in java", "std::cout", None, "cpp"),
    ("in java", "Using Namespace STD;", None, "cpp"),
    ("in java", "#INCLUDE <IOSTREAM>", None, "java"),  # these two are case-sensitive
    ("in java", "STD::cout", None, "java"),
    ("in java", "#include <stdio.h>", None, "c"),
    ("in java", "#include<stdio.h>", None, "c"),
    ("in java", "#INCLUDE<STDIO.H>", None, "c"),
    ("in java", "#INCLUDE <STDIO.H>", None, "java"),
    ("in java", "def f(x):", None, "python"),
    ("in java", "x = 1\n    def f(x):", None, "python"),
    ("in java", "print(1)", None, "python"),
    ("in java", "Import os", None, "python"),
    ("in java", "From os", None, "python"),
    ("in java", "PRINT(1)", None, "java"),
    ("in java", "def f", None, "java"),

    # Order between the code rules: Java, JavaScript, C++, C, Python
    ("", "System.out.println(1); console.log(1)", None, "java"),
    ("", "console.log(1); std::cout", None, "javascript"),
    ("", "#include <stdio.h>\n#include <iostream>", None, "cpp"),
    ("", "#include <stdio.h>\nint main() { print(1); }", None, "c"),
    ("", "import os\nprint(1)  # like console.log", None, "javascript"),  # known bug: a comment decides

    # known bug: "import " and "from " mean Python in every language
    ("in java", "import java.util.List;\nclass A {}", None, "python"),
    ("in javascript", "import x from 'y'", None, "python"),
    ("in java", "// taken from the book", None, "python"),
    # known bug: C++ without the space in the include is not recognised
    ("", "#include<iostream>\nint main() { cout << 1; }", None, "python"),

    # No hint in the code: the prompt decides
    ("Use JavaScript", "", None, "javascript"),
    ("use Node.js", "", None, "javascript"),
    ("use nodejs", "", None, "javascript"),
    ("use Java", "", None, "java"),
    ("use C++", "", None, "cpp"),
    ("use cpp", "", None, "cpp"),
    ("the C language", "", None, "c"),
    ("some C code", "", None, "c"),
    ("use Python", "", None, "python"),
    ("hello", "", None, "python"),
    ("", "", None, "python"),
    ("hello", "x = 1", None, "python"),
    # Order between the prompt rules: JavaScript, Node, Java, C++, C, Python
    ("java or javascript", "", None, "javascript"),
    ("java with node.js", "", None, "javascript"),
    ("c++ or java", "", None, "java"),
    ("c code or c++", "", None, "cpp"),
    ("python or c code", "", None, "c"),
    ("port this from java to python", "", None, "java"),  # known bug: the target language is not understood
    # known bug: these fall through to Python
    ("a c program", "", None, "python"),
    ("write it in js", "", None, "python"),
    ("write it in rust", "", None, "python"),
])
def test_detect_language(agent, prompt, code, path, expected):
    assert agent.detect_language(prompt, code, path) == expected


def test_detect_language_needs_only_the_prompt(agent):
    assert agent.detect_language("use java") == "java"


# ------------------------------------------------------------- names and folders

@pytest.mark.parametrize("title, expected", [
    ("Quarterly Report", "quarterly_report.docx"),
    ("  --Q3: Sales & Costs (2026)!  ", "q3_sales_costs_2026.docx"),
    ("a__b", "a_b.docx"),
    ("../../etc/passwd", "etc_passwd.docx"),
    ("report.docx", "report_docx.docx"),
    ("", "generated_artifact.docx"), (None, "generated_artifact.docx"), ("!!!", "generated_artifact.docx"),
    ("x" * 60, "x" * 60 + ".docx"), ("x" * 61, "x" * 60 + ".docx"),
    ("x" * 59 + " y", "x" * 59 + "_.docx"),  # known bug: cut after trimming, so a "_" can stay at the end
    # known bug: letters outside a-z are dropped, so every title in another script gets the same name
    ("Café résumé", "caf_r_sum.docx"), ("रिपोर्ट", "generated_artifact.docx"),
    ("CON", "con.docx"),  # known bug: a reserved device name on Windows
])
def test_create_safe_filename(agent, title, expected):
    assert agent._create_safe_filename(title, ".docx") == expected


def test_create_safe_filename_adds_the_extension_as_given(agent):
    assert agent._create_safe_filename("a", "") == "a"
    assert agent._create_safe_filename("a", "PPTX") == "aPPTX"


@pytest.mark.parametrize("session_id, folder", [
    ("abc-DEF_123", "session_abc-DEF_123"),
    ("../../abc", "session_abc"),
    ("a b\\c:d", "session_abcd"),
    ("a/b", "session_ab"),  # known bug: "a/b" and "ab" share one folder
    ("éa", "session_a"),
])
def test_workspace_path(agent, session_id, folder):
    path = agent.get_workspace_path(session_id)
    assert path == os.path.join(agent.workspace_base, folder)
    assert os.path.isdir(path)
    assert agent.get_workspace_path(session_id) == path  # an existing folder is fine
    assert os.listdir(agent.workspace_base) == [folder]


@pytest.mark.parametrize("session_id", ["", "../..", "é", "  "])
def test_workspace_path_refuses_an_empty_id(agent, session_id):
    with pytest.raises(ValueError) as error:
        agent.get_workspace_path(session_id)
    assert str(error.value) == "Invalid session ID"
    assert not os.path.exists(agent.workspace_base)


# ------------------------------------------------------------- the router

LANGUAGES = ("python", "java", "javascript", "js", "c++", "cpp", "c")


@pytest.mark.parametrize("prompt, role", [
    ("", "general"), (None, "general"), ("Explain artificial intelligence", "general"),
    *[(f"about this {word}", "vision") for word in (
        "image", "photo", "picture", "screenshot", "diagram", "graph", "chart", "visual")],
    ("Describe the IMAGE", "vision"),

    ("write some code", "coder"), ("create some code", "coder"), ("generate some code", "coder"),
    ("give me some code", "coder"), ("provide some code", "coder"), ("WRITE CODE", "coder"),
    *[(f"a {language} {noun}", "coder") for language in (*LANGUAGES, "html", "css", "sql")
      for noun in ("program", "code", "script")],
    *[(f"{verb} the x{language} {noun}", "coder") for verb in ("write", "generate") for language in LANGUAGES
      for noun in ("program", "script")],  # the language may end a longer word, as in "cpython script"
    *[(f"{verb} {article}program in {language} x", "coder") for verb in ("write", "create") for article in ("", "a ")
      for language in LANGUAGES],
    *[(f"{verb} fizzbuzz in {language} x", "coder") for verb in ("solve", "implement") for language in LANGUAGES],
    *[(f"{verb} {this}code", "coder") for verb in ("debug", "fix", "refactor", "run") for this in ("", "this ")],
    ("explain this code", "coder"),
    ("run program", "coder"), ("run this program", "coder"), ("run script", "coder"), ("run this script", "coder"),

    ("explain code", "general"), ("fix the code", "general"), ("a cpython script", "general"),
    ("generate a program in python", "general"), ("a rust program", "general"), ("codes", "general"),
    ("write a sql query", "general"), ("implement fizzbuzz", "general"),
    ("run the code", "general"),  # known bug: only "run code" and "run this code" count
    ("write some\ncode", "general"),  # known bug: a line break between the words hides the request
    ("write to me about the postcode", "coder"),  # known bug: "code" may end any word
    ("explain this paragraph", "vision"), ("what is photosynthesis?", "vision"),  # known bug: words inside words
    ("write python code that draws a chart", "vision"),  # known bug: vision words win over a coding request
])
def test_router_roles_by_prompt(prompt, role):
    assert TaskRouter().route_role(prompt) == role


@pytest.mark.parametrize("extensions, role", [
    (".png .jpg .jpeg .webp .bmp .gif .pdf .PNG .PDF", "vision"),
    (".py .js .java .cpp .c .html .css .sql .sh .json .PY", "coder"),
    (".txt .md .csv .docx .unknown", "general"),
    (".mjs .cc .cxx", "general"),  # known bug: the agent calls these code files, the router does not
])
def test_router_roles_by_file(extensions, role):
    for extension in extensions.split():
        # The file decides alone, whatever the prompt says
        for prompt in ("", None, "write code", "describe the image"):
            assert TaskRouter().route_role(prompt, "/dir.py/file" + extension) == role, extension


def test_router_files_without_extension():
    assert TaskRouter().route_role("write code", "Makefile") == "general"
    assert TaskRouter().route_role("write code", "") == "coder"  # no file: the prompt decides


def test_router_returns_the_model_of_the_role(monkeypatch):
    for role in ("general", "coder", "vision"):
        monkeypatch.setenv(f"SOVEREIGN_MODEL_{role.upper()}", f"{role}-model")
    router = TaskRouter()
    assert router.route("hello") == "general-model"
    assert router.route("write code") == "coder-model"
    assert router.route("hello", "a.pdf") == "vision-model"
    assert router.route("hello", file_path="a.py") == "coder-model"
