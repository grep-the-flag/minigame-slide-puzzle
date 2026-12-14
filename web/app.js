// The page shows a move at once and sends it. The board that counts is the server's: what comes back
// from there replaces what is shown here.
//
// The answer that wins holds the loot, and access can end right after it. From then on this page asks
// for nothing any more: everything it shows, copies and saves is already here.

import { keep, preferred, texts } from "./texts.js";

/** @typedef {{ solved: false, tiles: number[], moves: number }} Board */
/** @typedef {{ private_key: string, public_key: string }} KeyPair */
/** @typedef {{ name: string, type: "token", value: string }} Word */
/** @typedef {{ name: string, type: "ssh_keypair", value: KeyPair }} Keys */
/** @typedef {{ solved: true, loot: (Word | Keys)[] }} Won */

const SIZE = 4;
const BATCH = 64; // the most tiles the server takes at once
const LOOK_MS = 15_000; // how often a visible page asks whether a teammate has finished
const ANSWER_MS = 15_000;
const WAIT_MS = 1_000; // after a failure, doubled each time
const LONGEST_WAIT_MS = 15_000;

let language = preferred();
/** The server's board as last heard. @type {Board | undefined} */
let board;
/** What has been moved here since, in order. @type {number[]} */
let ahead = [];
/** The loot, once there is some to show. @type {Won | undefined} */
let won;
let closed = false;
let asking = false;
let wait = WAIT_MS;

// --- what is shown ------------------------------------------------------------------------------

/**
 * @template {HTMLElement} T
 * @param {string} id
 * @param {new () => T} kind
 */
function element(id, kind) {
  const found = document.getElementById(id);
  if (!(found instanceof kind)) throw new Error(id);
  return found;
}

const shown = {
  board: element("board", HTMLElement),
  moves: element("moves", HTMLOutputElement),
  trouble: element("trouble", HTMLElement),
  said: element("said", HTMLElement),
  loot: element("loot", HTMLElement),
  language: element("language", HTMLButtonElement),
  again: element("again", HTMLButtonElement),
};
const tiles = Array.from({ length: SIZE * SIZE - 1 }, (_, at) => makeTile(at + 1));
shown.board.append(...tiles);

/** @param {number} number */
function makeTile(number) {
  const tile = document.createElement("button");
  tile.type = "button";
  tile.className = "tile";
  tile.textContent = String(number);
  tile.addEventListener("click", () => move(number));
  return tile;
}

/** The server's board with the moves made here since. @param {Board} from */
function position(from) {
  const cells = [...from.tiles];
  for (const tile of ahead) swap(cells, tile);
  return cells;
}

/** @param {number[]} cells @param {number} tile */
function swap(cells, tile) {
  const gap = cells.indexOf(0);
  cells[cells.indexOf(tile)] = 0;
  cells[gap] = tile;
}

/** @param {number[]} cells */
function inOrder(cells) {
  return cells.every((tile, at) => tile === (at + 1) % cells.length);
}

/** @param {number[]} cells @param {number} tile */
function nextToGap(cells, tile) {
  const [gap, at] = [cells.indexOf(0), cells.indexOf(tile)];
  const rows = Math.abs(Math.floor(gap / SIZE) - Math.floor(at / SIZE));
  return rows + Math.abs((gap % SIZE) - (at % SIZE)) === 1;
}

function draw() {
  document.documentElement.lang = language;
  const said = texts[language];
  document.title = said.title;
  for (const place of document.querySelectorAll("[data-text]")) {
    place.textContent = text(place.getAttribute("data-text"));
  }
  for (const place of document.querySelectorAll("[data-label]")) {
    place.setAttribute("aria-label", text(place.getAttribute("data-label")));
  }
  const other = language === "en" ? "de" : "en";
  shown.language.textContent = texts[other].language;
  shown.language.lang = other;

  element("game", HTMLElement).hidden = closed || won !== undefined || board === undefined;
  element("won", HTMLElement).hidden = won === undefined;
  element("closed", HTMLElement).hidden = won !== undefined || !closed;
  if (won !== undefined) return drawLoot(won);
  if (board !== undefined) drawBoard(board);
}

/** @param {string | null} key */
function text(key) {
  const found = Object.entries(texts[language]).find(([name]) => name === key)?.[1];
  return typeof found === "string" ? found : "";
}

/** @param {Board} from */
function drawBoard(from) {
  const cells = position(from);
  for (const [index, tile] of tiles.entries()) {
    const at = cells.indexOf(index + 1);
    tile.style.setProperty("--row", String(Math.floor(at / SIZE)));
    tile.style.setProperty("--column", String(at % SIZE));
    tile.setAttribute("aria-label", texts[language].tile(index + 1));
    tile.setAttribute("aria-disabled", String(!nextToGap(cells, index + 1)));
    tile.classList.toggle("placed", at === index);
  }
  shown.moves.value = String(from.moves + ahead.length);
}

/** Every value is text and stays text. @param {Won} from */
function drawLoot(from) {
  const said = texts[language];
  const parts = from.loot.flatMap((one) =>
    one.type === "token"
      ? [piece(said.word, one.value)]
      : [
          piece(said.privateKey, one.value.private_key, one.name),
          piece(said.publicKey, one.value.public_key),
        ],
  );
  const note = document.createElement("p");
  note.textContent = parts.length > 0 ? said.keep : said.nothing;
  note.className = parts.length > 0 ? "keep" : "";
  shown.loot.replaceChildren(note, ...parts);
}

/**
 * One value with what can be done with it.
 * @param {string} name
 * @param {string} value
 * @param {string} [file] the name to save it under
 */
function piece(name, value, file) {
  const field = document.createElement("textarea");
  field.readOnly = true;
  field.value = value;
  field.rows = value.trimEnd().split("\n").length;
  field.spellcheck = false;
  const label = document.createElement("label");
  label.append(name, field);

  const copy = button(texts[language].copy, async () => {
    try {
      await navigator.clipboard.writeText(value);
      copy.textContent = texts[language].copied;
    } catch {
      field.select();
      copy.textContent = texts[language].selected;
    }
  });
  const actions = document.createElement("p");
  actions.append(copy);
  if (file !== undefined) {
    // Byte for byte: a key that lost its last line break on the way is refused by `ssh`.
    actions.append(button(texts[language].save, () => save(file, value)));
  }
  const part = document.createElement("div");
  part.className = "piece";
  part.append(label, actions);
  return part;
}

/** @param {string} name @param {() => void} work */
function button(name, work) {
  const made = document.createElement("button");
  made.type = "button";
  made.textContent = name;
  made.addEventListener("click", work);
  return made;
}

/** @param {string} name @param {string} value */
function save(name, value) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([value], { type: "application/octet-stream" }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
}

// --- playing ------------------------------------------------------------------------------------

/** @param {number} tile */
function move(tile) {
  if (board === undefined || won !== undefined || closed) return;
  const cells = position(board);
  if (inOrder(cells) || !nextToGap(cells, tile)) return;
  ahead.push(tile);
  shown.said.textContent = texts[language].moved(tile);
  draw();
  void talk();
}

/** The tile that an arrow pushes into the gap. @param {string} key */
function pushed(key) {
  if (board === undefined) return undefined;
  const cells = position(board);
  const gap = cells.indexOf(0);
  const [row, column] = [Math.floor(gap / SIZE), gap % SIZE];
  if (key === "ArrowUp" && row < SIZE - 1) return cells[gap + SIZE];
  if (key === "ArrowDown" && row > 0) return cells[gap - SIZE];
  if (key === "ArrowLeft" && column < SIZE - 1) return cells[gap + 1];
  if (key === "ArrowRight" && column > 0) return cells[gap - 1];
  return undefined;
}

// --- the server ---------------------------------------------------------------------------------

/** One request at a time: what has been moved here, or else a look at how things stand. Until there
 * is a board it goes on asking. */
async function talk() {
  if (asking || won !== undefined || closed) return;
  asking = true;
  try {
    do {
      await ask();
    } while ((ahead.length > 0 || board === undefined) && won === undefined && !closed);
  } finally {
    asking = false;
  }
}

async function ask() {
  const batch = ahead.slice(0, BATCH);
  /** @type {Response} */
  let answer;
  /** @type {Board | Won | undefined} */
  let heard;
  try {
    answer = await fetch(...request(batch));
    if (answer.status === 200 || answer.status === 409) heard = await answer.json();
  } catch {
    return later();
  }
  if (answer.status === 403) return close();
  if (answer.status === 400) {
    ahead = []; // what was shown here was never possible there: back to what was last heard
    return draw();
  }
  if (heard === undefined) return later();

  wait = WAIT_MS;
  shown.trouble.textContent = "";
  if (heard.solved) return win(heard);
  ahead = answer.status === 200 ? ahead.slice(batch.length) : [];
  board = heard;
  draw();
}

/**
 * @param {number[]} batch
 * @returns {[string, RequestInit]}
 */
function request(batch) {
  const signal = AbortSignal.timeout(ANSWER_MS);
  if (batch.length === 0 || board === undefined) return ["/api/state", { signal }];
  const body = JSON.stringify({ from: board.moves, tiles: batch });
  const headers = { "Content-Type": "application/json" };
  return ["/api/moves", { method: "POST", headers, body, signal }];
}

/** Whether the request arrived is not known, and need not be: what it says fits once. */
async function later() {
  if (wait > WAIT_MS || board === undefined) shown.trouble.textContent = texts[language].trouble;
  await new Promise((done) => setTimeout(done, wait));
  wait = Math.min(wait * 2, LONGEST_WAIT_MS);
}

/** @param {Won} heard */
function win(heard) {
  won = heard;
  ahead = [];
  draw();
  window.scrollTo(0, 0);
  /** @type {HTMLElement | null} */ (document.querySelector("#won h2"))?.focus();
}

function close() {
  closed = true;
  ahead = [];
  draw();
  /** @type {HTMLElement | null} */ (document.querySelector("#closed h2"))?.focus();
}

// --- the start ----------------------------------------------------------------------------------

shown.language.addEventListener("click", () => {
  language = language === "en" ? "de" : "en";
  keep(language);
  draw();
});
shown.again.addEventListener("click", () => {
  closed = false;
  void talk();
});
document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const tile = pushed(event.key);
  if (tile === undefined || won !== undefined || closed) return;
  event.preventDefault();
  move(tile);
});
setInterval(() => {
  if (document.visibilityState === "visible") void talk();
}, LOOK_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void talk();
});

draw();
void talk();
