import type {ClientKeyEvent, EngineInterface, Register} from 'claude-code';

/** zsh's default WORDCHARS, used when the variable is unset. Set-but-empty is respected as empty. */
const ZSH_DEFAULT_WORDCHARS = '*?_-.[]~=/&;!#$%^(){}<>';

const ALPHANUMERIC = /^[\p{L}\p{M}\p{N}]$/u;

/**
 * Scripts written without spaces between words. zle sees a run of them as one
 * word; a dictionary splits it instead, here and wherever such a run meets
 * another script (`API调用` breaks before `调`).
 */
const UNSPACED_SCRIPT =
  /[\p{scx=Han}\p{scx=Hiragana}\p{scx=Katakana}\p{scx=Thai}\p{scx=Lao}\p{scx=Khmer}\p{scx=Myanmar}]/u;

/**
 * How far either side of the cursor the dictionary looks, in code units. Its
 * cost grows with the unspaced text it is given, so the window keeps a
 * keystroke constant-time however long the draft runs without punctuation.
 */
const DICTIONARY_WINDOW = 256;

const wordSegmenter = new Intl.Segmenter(undefined, {granularity: 'word'});

/**
 * The keys zsh's emacs keymap binds to its word widgets. Doubles as the hook's
 * matcher, so ordinary typing never reaches the plugin.
 */
const WORD_KEYS = [
  {key: 'w', ctrl: true},
  {key: 'backspace', meta: true},
  {key: /^[bfd]$/, meta: true},
] as const;

/** Whether one code point counts as part of a word. */
type IsWordChar = (char: string) => boolean;

/** The zle widgets this mod reimplements, named as zsh names them. */
type Widget =
  | 'backward-kill-word'
  | 'backward-word'
  | 'forward-word'
  | 'kill-word';

/** The prompt box after an edit. */
interface PromptBox {
  text: string;
  cursor: number;
}

/** Maps a key press to the zle widget zsh's emacs keymap binds it to. */
function widgetOf(keyEvent: ClientKeyEvent): Widget | undefined {
  const {key, ctrl, meta, shift} = keyEvent;
  if (shift) return undefined;
  if (ctrl && !meta) return key === 'w' ? 'backward-kill-word' : undefined;
  if (!meta || ctrl) return undefined;
  switch (key) {
    case 'backspace':
      return 'backward-kill-word';
    case 'b':
      return 'backward-word';
    case 'f':
      return 'forward-word';
    case 'd':
      return 'kill-word';
    default:
      return undefined;
  }
}

/** Builds the word-character test zle uses: alphanumerics plus WORDCHARS. */
function makeIsWordChar(wordchars: string): IsWordChar {
  const extraWordChars = new Set(wordchars);
  return (char) => extraWordChars.has(char) || ALPHANUMERIC.test(char);
}

function isHighSurrogate(codeUnit: number): boolean {
  return codeUnit >= 0xd800 && codeUnit <= 0xdbff;
}

function isLowSurrogate(codeUnit: number): boolean {
  return codeUnit >= 0xdc00 && codeUnit <= 0xdfff;
}

// Steps by code point, so a scan costs the length of the word, not of the draft.
function previousCodePointIndex(text: string, index: number): number {
  const isPair =
    index >= 2 &&
    isLowSurrogate(text.charCodeAt(index - 1)) &&
    isHighSurrogate(text.charCodeAt(index - 2));
  return isPair ? index - 2 : index - 1;
}

function nextCodePointIndex(text: string, index: number): number {
  return index + ((text.codePointAt(index) ?? 0) > 0xffff ? 2 : 1);
}

/** Moves left from `index` while code points are (or, with `overWords` false, are not) word chars. */
function skipBackward(
  text: string,
  index: number,
  isWordChar: IsWordChar,
  overWords: boolean,
): number {
  while (index > 0) {
    const previous = previousCodePointIndex(text, index);
    if (isWordChar(text.slice(previous, index)) !== overWords) break;
    index = previous;
  }
  return index;
}

/** Moves right from `index` while code points are (or, with `overWords` false, are not) word chars. */
function skipForward(
  text: string,
  index: number,
  isWordChar: IsWordChar,
  overWords: boolean,
): number {
  while (index < text.length) {
    const next = nextCodePointIndex(text, index);
    if (isWordChar(text.slice(index, next)) !== overWords) break;
    index = next;
  }
  return index;
}

/** Moves `index` back to a code point's start if it splits a surrogate pair. */
function codePointFloor(text: string, index: number): number {
  const splitsPair =
    index > 0 &&
    index < text.length &&
    isLowSurrogate(text.charCodeAt(index)) &&
    isHighSurrogate(text.charCodeAt(index - 1));
  return splitsPair ? index - 1 : index;
}

/** Whether the code point before or at `index` is in an unspaced script. */
function touchesUnspacedScript(text: string, index: number): boolean {
  const before = text.slice(previousCodePointIndex(text, index), index);
  const after = text.slice(index, nextCodePointIndex(text, index));
  return UNSPACED_SCRIPT.test(before) || UNSPACED_SCRIPT.test(after);
}

/**
 * The dictionary's word boundaries inside `[from, to)`, as indices into
 * `text`, ends excluded. Only those touching an unspaced script count, so
 * WORDCHARS alone still decides between, say, `foo` and `.bar`.
 */
function dictionaryBoundaries(
  text: string,
  from: number,
  to: number,
): number[] {
  const chunk = text.slice(from, to);
  if (!UNSPACED_SCRIPT.test(chunk)) return [];
  const boundaries: number[] = [];
  for (const {index} of wordSegmenter.segment(chunk)) {
    const at = from + index;
    if (index > 0 && touchesUnspacedScript(text, at)) boundaries.push(at);
  }
  return boundaries;
}

/** The word chars around `index`, as zle sees them: `[start, end)`. */
interface WordRun {
  start: number;
  end: number;
}

function wordRunAt(
  text: string,
  index: number,
  isWordChar: IsWordChar,
): WordRun {
  return {
    start: skipBackward(text, index, isWordChar, true),
    end: skipForward(text, index, isWordChar, true),
  };
}

/** The dictionary boundaries of `run` within the window around `index`. */
function boundariesNear(text: string, index: number, run: WordRun): number[] {
  const from = codePointFloor(
    text,
    Math.max(run.start, index - DICTIONARY_WINDOW),
  );
  const to = codePointFloor(text, Math.min(run.end, index + DICTIONARY_WINDOW));
  return dictionaryBoundaries(text, from, to);
}

/** The start of the word ending at or containing `index`. */
function wordStartBefore(
  text: string,
  index: number,
  isWordChar: IsWordChar,
): number {
  const run = wordRunAt(text, index, isWordChar);
  const inside = boundariesNear(text, index, run).filter((b) => b < index);
  return inside.at(-1) ?? run.start;
}

/** The end of the word starting at or containing `index`. */
function wordEndAfter(
  text: string,
  index: number,
  isWordChar: IsWordChar,
): number {
  const run = wordRunAt(text, index, isWordChar);
  return boundariesNear(text, index, run).find((b) => b > index) ?? run.end;
}

/** Where zle's backward-word lands: back over separators, then over the word. */
function backwardWordIndex(
  text: string,
  cursor: number,
  isWordChar: IsWordChar,
): number {
  return wordStartBefore(
    text,
    skipBackward(text, cursor, isWordChar, false),
    isWordChar,
  );
}

/** Where zle's forward-word lands: over the word, then over separators, to the next word's start. */
function forwardWordIndex(
  text: string,
  cursor: number,
  isWordChar: IsWordChar,
): number {
  return skipForward(
    text,
    wordEndAfter(text, cursor, isWordChar),
    isWordChar,
    false,
  );
}

/** Where zle's kill-word stops: over separators, then to the end of the word. */
function killWordEndIndex(
  text: string,
  cursor: number,
  isWordChar: IsWordChar,
): number {
  return wordEndAfter(
    text,
    skipForward(text, cursor, isWordChar, false),
    isWordChar,
  );
}

/** Runs one widget against the draft, as zle would. */
function applyWidget(
  widget: Widget,
  text: string,
  cursor: number,
  isWordChar: IsWordChar,
): PromptBox {
  switch (widget) {
    case 'backward-kill-word': {
      const start = backwardWordIndex(text, cursor, isWordChar);
      return {text: text.slice(0, start) + text.slice(cursor), cursor: start};
    }
    case 'kill-word': {
      const end = killWordEndIndex(text, cursor, isWordChar);
      return {text: text.slice(0, cursor) + text.slice(end), cursor};
    }
    case 'backward-word':
      return {text, cursor: backwardWordIndex(text, cursor, isWordChar)};
    case 'forward-word':
      return {text, cursor: forwardWordIndex(text, cursor, isWordChar)};
    default: {
      const unhandled: never = widget;
      throw new Error(`unhandled widget: ${unhandled}`);
    }
  }
}

// The process environment is fixed for the session, so WORDCHARS is read once
// per load. Once read it is a plain value, and the hook answers synchronously
// well within its 50ms budget.
let loadedIsWordChar: IsWordChar | undefined;
let loadingIsWordChar: Promise<IsWordChar> | undefined;

function loadIsWordChar($: EngineInterface): Promise<IsWordChar> {
  loadingIsWordChar ??= $.env.get('WORDCHARS').then((wordchars) => {
    loadedIsWordChar = makeIsWordChar(wordchars ?? ZSH_DEFAULT_WORDCHARS);
    return loadedIsWordChar;
  });
  return loadingIsWordChar;
}

// Relies on engine behavior that the hooks documentation does not describe.
// The editor changes the draft at once, and the engine paints that change
// before the `prompt.edit` answer arrives. When the editor result and the zle
// result differ, the draft flickers. The engine holds the frame for the answer
// only when the hook is one that paints the draft. A hook becomes one when it
// calls `$.prompt.paint` with decorations inside a `prompt.edit` dispatch. If
// an engine update removes this behavior, the flicker comes back, and the
// edit result stays correct.
//
// A `ui.key` hook that writes the result with `$.prompt.fill` does not
// flicker. But `$.prompt.fill` saves no undo point, so undo cannot get back
// the killed text.
let isPainter = false;

async function becomePainter($: EngineInterface): Promise<void> {
  const box = await $.prompt.read();
  if (box.text === '') return;
  const {isPainted} = await $.prompt.paint({
    text: box.text,
    decorations: [{start: 0, end: 1}],
  });
  if (!isPainted) return;
  isPainter = true;
  // Clears the decoration at once, so it never shows.
  await $.prompt.paint({text: box.text, decorations: []});
}

export const register: Register = (on) => {
  on('session.start', ($, e, next) => {
    void loadIsWordChar($);
    return next(e);
  });

  on('prompt.edit', {key: WORD_KEYS}, async ($, e, next) => {
    const widget = e.key && widgetOf(e.key);
    if (!widget) return next(e);
    if (!isPainter) await becomePainter($).catch(() => {});
    const isWordChar = loadedIsWordChar ?? (await loadIsWordChar($));
    return applyWidget(widget, e.text, e.cursor, isWordChar);
  });
};
