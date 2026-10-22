// What a note on a range of frames asks the director to do. The keys are the studio's note intents (animator/studio.py NOTE_INTENTS).
// [key, label in the note dialog, the same as a phrase in a sentence, what the director does, short label for a card]
export const INTENTS = [
  ['conform', 'Conform the primary frame to its neighbours', 'conform the primary frame to its neighbours', 'The director redraws the primary frame so it fits the frames around it.', 'Conform'],
  ['replace', 'Replace these frames', 'replace these frames', 'The director draws these frames again.', 'Replace'],
  ['add', 'Add frames between', 'add frames between', 'The director adds new frames inside the range.', 'Add frames'],
  ['retime', 'Retime', 'retime', 'The director changes the timing of these frames: holds, spacing or speed.', 'Retime'],
  ['other', 'Other', 'other', 'Something else: the note says what.', 'Other'],
];
const find = (key) => INTENTS.find((i) => i[0] === key);
export const intentShort = (key) => find(key)?.[4] || key;
export const intentPhrase = (key) => find(key)?.[2] || key;
