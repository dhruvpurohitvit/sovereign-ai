import { useEffect, useRef, useState } from "react";
import { request } from "../../api";
import { forReading, PIECE, RATE, SentenceFinder, toWav } from "./recording";

/**
 * The voice switch. While it is on, the page listens, sends each sentence to this computer's speech program and gives
 * the words to `onSaid(text, agent)`. It does not listen while an answer is made (`busy`) or read aloud.
 */
export function useVoice({ busy, onSaid, onError }) {
  const [offered, setOffered] = useState(false);
  const [on, setOn] = useState(false);
  const [state, setState] = useState("listening"); // or "understanding", "reading"
  const live = useRef(null); // the microphone and what hangs on it
  const waiting = useRef(false); // a sentence is being understood
  const latest = useRef({});
  useEffect(() => {
    latest.current = { busy, onSaid, onError };
  });

  useEffect(() => {
    // Browsers give the microphone only to https pages and to this computer itself.
    if (navigator.mediaDevices?.getUserMedia) request("/voice").then((voice) => setOffered(voice.on)).catch(() => {});
    return stop;
  }, []);

  function stop() {
    window.speechSynthesis?.cancel();
    live.current?.stream.getTracks().forEach((track) => track.stop());
    live.current?.context.close();
    live.current = null;
    waiting.current = false;
  }

  async function understand(pieces, session) {
    waiting.current = true;
    setState("understanding");
    try {
      const { text, agent } = await request("/voice/text", { method: "POST", body: toWav(pieces) });
      if (live.current === session && text) latest.current.onSaid(text, agent);
    } catch (error) {
      if (live.current === session) latest.current.onError(error.message);
    }
    if (live.current !== session) return;
    waiting.current = false;
    setState("listening");
  }

  async function toggle() {
    if (on) {
      stop();
      setOn(false);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      const context = new AudioContext({ sampleRate: RATE });
      const tap = context.createScriptProcessor(PIECE, 1, 1);
      const finder = new SentenceFinder();
      const session = { stream, context };
      tap.onaudioprocess = (event) => {
        if (waiting.current || latest.current.busy || window.speechSynthesis?.speaking) {
          finder.reset();
          return;
        }
        const sentence = finder.add(event.inputBuffer.getChannelData(0).slice());
        if (sentence) understand(sentence, session);
      };
      context.createMediaStreamSource(stream).connect(tap);
      tap.connect(context.destination); // it stays silent, but without this nothing arrives
      live.current = session;
      window.speechSynthesis?.getVoices(); // the first call only makes the browser load them
      setState("listening");
      setOn(true);
    } catch (error) {
      latest.current.onError(error.name === "NotAllowedError"
        ? "The browser may not use the microphone. Allow it next to the address, then press Voice again."
        : "No microphone was found.");
    }
  }

  /** Reads an answer aloud, only with a voice that is on this computer. */
  function read(answer) {
    const voice = live.current && window.speechSynthesis?.getVoices().find((one) => one.localService && one.lang.startsWith("en"));
    if (!voice || !answer) return;
    const words = new SpeechSynthesisUtterance(forReading(answer));
    words.voice = voice;
    words.onstart = () => setState("reading");
    words.onend = words.onerror = () => setState("listening");
    window.speechSynthesis.speak(words);
  }

  return { offered, on, state: busy ? "answering" : state, toggle, read, quiet: () => window.speechSynthesis?.cancel() };
}
