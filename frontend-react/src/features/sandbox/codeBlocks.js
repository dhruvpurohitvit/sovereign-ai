// Splits an answer into text and code, and tells which code is Python.
// Coding answers arrive as bare code without fences, so the look of the text has to decide.

const FENCE = /^[ \t]*```[ \t]*([\w+#-]*)[^\n]*\n([\s\S]*?)^[ \t]*```[ \t]*$/gm;
const PYTHON_START = /^(from [\w.]+ import |import \w|(async )?def \w+\(|class \w+.*:|@\w|# |#!.*python|"""|'''|print\(|\w+ = )/;
const PYTHON_LINE = /^\s*((async )?def \w+\(.*:|class \w+.*:|import [\w.]+( as \w+)?(, ?[\w.]+)*|from [\w.]+ import .+|print\(.*)\s*(#.*)?$/m;
const OTHER_LANGUAGE = /;\s*$|\)\s*\{\s*$|^#include|console\.log|^\s*(const|let|var) /m;

export function looksLikePython(text) {
  return PYTHON_START.test(text.trimStart()) && PYTHON_LINE.test(text) && !OTHER_LANGUAGE.test(text);
}

/** [{type: "text" | "code", text, python}] in the order of the answer. */
export function splitAnswer(content) {
  const parts = [];
  let end = 0;
  for (const match of content.matchAll(FENCE)) {
    const [whole, label, code] = match;
    if (content.slice(end, match.index).trim()) parts.push({ type: "text", text: content.slice(end, match.index).trim() });
    const python = label ? ["python", "python3", "py"].includes(label.toLowerCase()) : looksLikePython(code);
    parts.push({ type: "code", text: code.trimEnd(), python });
    end = match.index + whole.length;
  }
  if (!parts.length && looksLikePython(content)) return [{ type: "code", text: content, python: true }];
  if (content.slice(end).trim()) parts.push({ type: "text", text: content.slice(end).trim() });
  return parts;
}
