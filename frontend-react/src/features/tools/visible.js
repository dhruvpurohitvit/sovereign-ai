// Text from outside: a tool's author, or another app. React shows it as plain text; hidden characters are made visible, because they can
// reverse or hide what the owner is about to approve.
export const visible = (text) =>
  // eslint-disable-next-line no-control-regex
  text.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]|\p{Cf}/gu, (letter) =>
    `[U+${letter.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`);
