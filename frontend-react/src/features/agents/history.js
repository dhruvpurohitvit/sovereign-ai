function stepsOf(row) {
  if (!row.model_used?.startsWith("agent-")) return null; // the normal chat keeps other things in these rows
  try {
    return JSON.parse(row.content).tool_steps;
  } catch {
    return null;
  }
}

// The messages to show. The tool steps are saved as a row of their own after the answer they belong to.
export function shownMessages(history) {
  const shown = [];
  for (const row of history) {
    if (["user", "assistant"].includes(row.role)) shown.push(row);
    else if (row.role === "tool" && shown.length && stepsOf(row)) {
      shown.push({ ...shown.pop(), toolSteps: stepsOf(row) });
    }
  }
  return shown;
}
