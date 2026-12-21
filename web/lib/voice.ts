// Browser Web Speech API helpers: speech-to-text (SpeechRecognition) and text-to-speech (speechSynthesis).
// Voice only fills the message box and reads replies aloud. A spoken "yes" is sent as an ordinary chat message,
// so the server's approval step decides what it means, exactly as for typed text.

type RecognitionResultList = ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;

export type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { results: RecognitionResultList }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type RecognitionCtor = new () => Recognition;

const VOICE_KEY = "twiggy_speak_replies";
const DEVANAGARI = /[\u0900-\u097F]/;

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export const canListen = () => recognitionCtor() !== null;
export const canSpeak = () => typeof window !== "undefined" && "speechSynthesis" in window;

// One utterance per press: interim text streams into the box, and recognition stops after a pause.
export function listen(onText: (text: string) => void, onError: (error: string) => void, onEnd: () => void): Recognition | null {
  const Ctor = recognitionCtor();
  if (!Ctor) return null;
  const rec = new Ctor();
  rec.lang = "en-IN"; // Indian English also transcribes romanised Hinglish
  rec.interimResults = true;
  rec.continuous = false;
  rec.onresult = (e) => {
    onText(Array.from(e.results, (r) => r[0]?.transcript ?? "").join("").trim());
  };
  rec.onerror = (e) => onError(e.error);
  rec.onend = onEnd;
  rec.start();
  return rec;
}

export function speak(text: string) {
  if (!canSpeak() || !text.trim()) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text.replaceAll("₹", "rupees "));
  u.lang = DEVANAGARI.test(text) ? "hi-IN" : "en-IN";
  window.speechSynthesis.speak(u);
}

export function stopSpeaking() {
  if (canSpeak()) window.speechSynthesis.cancel();
}

export const speakPref = {
  get: () => typeof window !== "undefined" && localStorage.getItem(VOICE_KEY) === "1",
  set: (on: boolean) => localStorage.setItem(VOICE_KEY, on ? "1" : "0"),
};

export function micErrorMessage(error: string): string | null {
  if (error === "no-speech" || error === "aborted") return null;
  if (error === "not-allowed" || error === "service-not-allowed") return "Microphone access was blocked. Allow it in the browser to use voice.";
  if (error === "audio-capture") return "No microphone was found.";
  if (error === "network") return "Speech recognition needs a network connection in this browser.";
  return `Voice input failed (${error}).`;
}
