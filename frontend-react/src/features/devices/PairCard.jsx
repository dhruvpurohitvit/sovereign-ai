import { useEffect, useState } from "react";
import { api } from "../../api";

function PairingCode({ pair, secondsLeft, onDone }) {
  const isLocalhost = /\/\/(localhost|127\.0\.0\.1)/.test(pair.url);
  return (
    <div className="pair-qr">
      {pair.qr_svg ? (
        <div className="qr" dangerouslySetInnerHTML={{ __html: pair.qr_svg }} />
      ) : (
        <p className="muted">Install the <code>segno</code> package to show a QR code.</p>
      )}
      <div>
        <p>Or open this address on the phone:</p>
        <code className="pair-url">{pair.url}</code>
        <p className="pair-code">Code: <strong>{pair.code}</strong></p>
        <p className="muted">
          Works once. Expires in {Math.floor(secondsLeft / 60)}:{String(secondsLeft % 60).padStart(2, "0")}.
        </p>
        {isLocalhost && (
          <p className="notice error">
            This address only works on this computer. Start the server with <code>--host 0.0.0.0</code> or set
            SOVEREIGN_PUBLIC_URL (see README).
          </p>
        )}
        <button className="secondary" onClick={onDone}>Done</button>
      </div>
    </div>
  );
}

// Makes a one-time pairing code and counts it down. `onClose` runs when it expires or is dismissed.
export default function PairCard({ onClose, setError }) {
  const [pair, setPair] = useState(null);
  const [secondsLeft, setSecondsLeft] = useState(0);

  useEffect(() => {
    if (!pair) return undefined;
    const timer = setInterval(() => {
      setSecondsLeft((left) => {
        if (left <= 1) {
          clearInterval(timer);
          setPair(null);
          onClose();
          return 0;
        }
        return left - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [pair, onClose]);

  async function startPairing() {
    setError("");
    try {
      const result = await api.pairStart();
      setPair(result);
      setSecondsLeft(result.expires_in);
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  function dismiss() {
    setPair(null);
    onClose();
  }

  return (
    <section className="pair-card">
      {!pair ? (
        <>
          <ol className="steps">
            <li>Connect your phone to the same Wi-Fi as this computer (or install Tailscale on both).</li>
            <li>Press the button below and scan the QR code with your phone's camera.</li>
            <li>On the phone, choose <strong>Add to Home screen</strong> to use it like an app.</li>
          </ol>
          <button className="primary" onClick={startPairing}>Show pairing QR code</button>
        </>
      ) : (
        <PairingCode pair={pair} secondsLeft={secondsLeft} onDone={dismiss} />
      )}
    </section>
  );
}
