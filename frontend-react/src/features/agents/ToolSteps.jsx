// What an agent did, under its answer. Plain text: a reason can repeat words of a tool that others wrote.
export default function ToolSteps({ steps }) {
  if (!steps?.length) return null;
  return (
    <details className="tool-steps" open>
      <summary>Tool steps ({steps.length})</summary>
      <ol>
        {steps.map((step, index) => (
          <li key={index}>{step.tool}: {step.allowed ? "allowed" : "refused"}. {step.why}</li>
        ))}
      </ol>
    </details>
  );
}
