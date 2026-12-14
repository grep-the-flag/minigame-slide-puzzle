// Everything the page says. `de` has the type of `en`, so a text that is missing in one language, or
// is there in one alone, does not pass the check.

const en = {
  language: "English",
  title: "Slide Puzzle",
  rule: "Bring the tiles into order, 1 to 15, row by row, with the gap at the bottom right. Click a tile next to the gap, or use the arrow keys.",
  board: "The puzzle",
  tile: (/** @type {number} */ number) => `Tile ${number}`,
  moved: (/** @type {number} */ number) => `Tile ${number} moved.`,
  moves: "Moves:",
  trouble: "No connection. Your moves are kept and sent again.",
  won: "Your team has solved the puzzle",
  reported: "The solve is reported by itself. There is nothing to enter anywhere.",
  keep: "Save it now. This game may close for your team at any moment. Once the event has recorded the solve, and while it runs, your team also finds this in the event's own pages.",
  nothing: "There is nothing to take along from here.",
  word: "Secret word",
  privateKey: "Private key",
  publicKey: "Public key",
  copy: "Copy",
  copied: "Copied",
  selected: "Selected: copy it with your keyboard",
  save: "Save as file",
  closed: "This game is closed for your team at the moment",
  closedWhy: "Somebody of your team may have finished it, or the event is paused. The event's own pages know which.",
  again: "Try again",
};

/** @type {typeof en} */
const de = {
  language: "Deutsch",
  title: "Schiebepuzzle",
  rule: "Bringe die Kacheln in die richtige Reihenfolge, 1 bis 15, Zeile für Zeile, mit der Lücke unten rechts. Klicke auf eine Kachel neben der Lücke oder nimm die Pfeiltasten.",
  board: "Das Puzzle",
  tile: (number) => `Kachel ${number}`,
  moved: (number) => `Kachel ${number} verschoben.`,
  moves: "Züge:",
  trouble: "Keine Verbindung. Deine Züge bleiben erhalten und werden nochmals gesendet.",
  won: "Dein Team hat das Puzzle gelöst",
  reported: "Die Lösung meldet sich von selbst. Es gibt nirgends etwas einzugeben.",
  keep: "Sichere es jetzt. Dieses Spiel kann für dein Team jederzeit zu Ende sein. Sobald der Event die Lösung verbucht hat und solange er läuft, findet dein Team dies auch auf den Seiten des Events.",
  nothing: "Von hier gibt es nichts mitzunehmen.",
  word: "Geheimes Wort",
  privateKey: "Privater Schlüssel",
  publicKey: "Öffentlicher Schlüssel",
  copy: "Kopieren",
  copied: "Kopiert",
  selected: "Markiert: kopiere es mit der Tastatur",
  save: "Als Datei sichern",
  closed: "Dieses Spiel ist für dein Team im Moment geschlossen",
  closedWhy: "Vielleicht hat es jemand aus deinem Team gelöst, oder der Event macht Pause. Was davon zutrifft, steht auf den Seiten des Events.",
  again: "Nochmals versuchen",
};

export const texts = { en, de };

/** @typedef {keyof typeof texts} Language */

/** The name this page keeps the choice under. */
const KEPT = "language";

/**
 * The language somebody has chosen here, or else the first of the browser's that there is.
 * @returns {Language}
 */
export function preferred() {
  const wanted = [kept(), ...navigator.languages.map((tag) => tag.toLowerCase().split("-")[0])];
  for (const language of wanted) {
    if (language === "en" || language === "de") return language;
  }
  return "en";
}

/** @param {Language} language */
export function keep(language) {
  try {
    localStorage.setItem(KEPT, language);
  } catch {
    // A browser that keeps nothing: the choice holds until the page is closed.
  }
}

function kept() {
  try {
    return localStorage.getItem(KEPT);
  } catch {
    return null;
  }
}
