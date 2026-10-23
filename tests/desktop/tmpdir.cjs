'use strict';
// Temporary folders for the tests of one file, removed when its tests are done.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { after } = require('node:test');

const made = [];
after(() => { for (const dir of made) fs.rmSync(dir, { recursive: true, force: true }); });

module.exports = (name) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `animator-${name}-`));
  made.push(dir);
  return dir;
};
