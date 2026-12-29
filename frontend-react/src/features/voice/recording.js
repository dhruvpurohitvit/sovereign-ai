// Finds where a sentence begins and ends in the sound of the microphone. No browser parts in here, so it can be tested alone.
export const RATE = 16000;
export const PIECE = 1024; // samples, 64 ms
const BEFORE = 6; // pieces kept from before the first loud one, so that no first letter is lost
const PAUSE = 18; // quiet pieces that end a sentence, about 1.2 seconds
const SHORTEST = 4; // loud pieces, about a quarter of a second
const LONGEST = Math.floor((55 * RATE) / PIECE);

export class SentenceFinder {
  constructor() {
    this.noise = 0.005; // how loud the room is
    this.reset();
  }

  reset() {
    this.pieces = [];
    this.loud = 0;
    this.quiet = 0;
    this.speaking = false;
  }

  /** Takes one piece. Returns the pieces of a finished sentence, or null. */
  add(piece) {
    let sum = 0;
    for (const value of piece) sum += value * value;
    const level = Math.sqrt(sum / piece.length);
    const isLoud = level > Math.max(0.01, this.noise * 3);
    if (!isLoud) this.noise = this.noise * 0.95 + level * 0.05;

    this.pieces.push(piece);
    if (isLoud) {
      this.loud += 1;
      this.quiet = 0;
      this.speaking = true;
    } else if (this.speaking) {
      this.quiet += 1;
    } else {
      this.pieces = this.pieces.slice(-BEFORE);
    }
    if (this.speaking && (this.quiet >= PAUSE || this.pieces.length >= LONGEST)) {
      const found = this.loud >= SHORTEST ? this.pieces : null;
      this.reset();
      return found;
    }
    return null;
  }
}

/** A WAV file: 16 kHz, mono, 16 bit. */
export function toWav(pieces) {
  const length = pieces.reduce((total, piece) => total + piece.length, 0);
  const view = new DataView(new ArrayBuffer(44 + length * 2));
  const text = (at, letters) => [...letters].forEach((letter, i) => view.setUint8(at + i, letter.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + length * 2, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, RATE, true);
  view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, length * 2, true);
  let at = 44;
  for (const piece of pieces) {
    for (const value of piece) {
      view.setInt16(at, Math.max(-1, Math.min(1, value)) * 32767, true);
      at += 2;
    }
  }
  return new Blob([view], { type: "audio/wav" });
}

/** What is read aloud: no code, no notes of Sovereign under the answer, no signs of formatting, and not a whole page. */
export function forReading(answer) {
  const said = answer.split(/\n\n(?:This chat contains text from|Tools that could not be used:)/)[0];
  const plain = said.replace(/```[\s\S]*?(```|$)/g, " (code) ").replace(/[*_#`>|]/g, " ").replace(/\s+/g, " ").trim();
  return plain.length > 600 ? `${plain.slice(0, 600)}. The rest is on the screen.` : plain;
}
