// The card and product mark shared by the sign-in and sign-up forms.
export default function AuthCard({ children }) {
  return (
    <main className="login-shell">
      <section className="login-card">
        <div className="brand">
          <span className="brand-mark">S</span>
          <div>
            <strong>Sovereign AI</strong>
            <small>Private local intelligence</small>
          </div>
        </div>
        {children}
      </section>
    </main>
  );
}
