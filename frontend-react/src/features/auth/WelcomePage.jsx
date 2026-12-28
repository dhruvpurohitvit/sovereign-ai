// Shown to visitors before they start signing in. A missing handler hides its button.
export default function WelcomePage({ onContinue, onSignup, onJoin }) {
  return (
    <main className="welcome-shell">
      <section className="welcome-content">
        <div className="welcome-brand">
          <span className="brand-mark">S</span>
          <span>SOVEREIGN AI WORKBENCH</span>
        </div>
        <div className="welcome-copy">
          <p className="eyebrow">LOCAL / PRIVATE / AIR-GAPPED</p>
          <h1>Sovereign AI Workbench</h1>
          <p>Local, private, air-gapped AI for sensitive work.</p>
          <button className="primary welcome-action" onClick={onContinue}>
            Sign in to continue <span aria-hidden="true">→</span>
          </button>
          {onSignup && (
            <button className="text-button welcome-signup" onClick={onSignup}>Create a new account</button>
          )}
          {onJoin && (
            <button className="text-button welcome-signup" onClick={onJoin}>I have an invite code</button>
          )}
          <p className="muted welcome-hint">
            On a phone? Open <strong>Phone &amp; devices</strong> on your computer and scan the QR code instead of
            typing a password.
          </p>
        </div>
        <div className="welcome-foot">
          <span>Built for confidential work</span>
          <span>Powered by your local models</span>
        </div>
      </section>
    </main>
  );
}
