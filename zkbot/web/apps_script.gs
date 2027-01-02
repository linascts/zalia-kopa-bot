/**
 * Žalia Kopa: savininkų lentelės.
 *
 * Šis scenarijus veikia jūsų Google paskyroje ir pildo savininkų lenteles pagal programėlės
 * (darbai.zaliakopa.lt) nurodymus. Jis liečia tik aplanką „Žalia Kopa – savininkų lentelės“.
 * KEY yra slaptas raktas: be jo scenarijus nieko nedaro. Niekam jo nesiųskite.
 */
const KEY = '__KEY__';
const VERSION = 6;
const TAG = 'zkbot';

/** Paleiskite vieną kartą redaktoriuje („Run“), kad Google paprašytų leidimų. */
function leidimai() {
  DriveApp.getRootFolder().getName();
  SpreadsheetApp.getActive();
  Logger.log('Leidimai suteikti.');
}

function doPost(e) {
  let out;
  const lock = LockService.getScriptLock();
  try {
    const q = JSON.parse(e.postData.contents);
    if (q.key !== KEY) throw new Error('Neteisingas raktas: įklijuokite naujausią scenarijų iš programėlės.');
    lock.waitLock(60000);
    out = { ping: ping_, open: open_, write: write_, share: share_ }[q.op](q);
  } catch (err) {
    out = { error: String((err && err.message) || err) };
  } finally {
    lock.releaseLock();
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}

function ping_() {
  DriveApp.getRootFolder().getName();
  return { version: VERSION };
}

/** The item with this ID, unless it is gone or in the trash; else one of ours with this tag; else null. */
function find_(id, getById, candidates, tag) {
  if (id) {
    try {
      const x = getById(id);
      if (!x.isTrashed()) return x;
    } catch (err) { /* deleted for good */ }
  }
  while (candidates.hasNext()) {
    const x = candidates.next();
    if (!x.isTrashed() && x.getDescription() === tag) return x;
  }
  return null;
}

function open_(q) {
  let tag = TAG + ':root';
  let root = find_(q.root, (id) => DriveApp.getFolderById(id), DriveApp.getFoldersByName(q.rootName), tag);
  if (!root) root = DriveApp.createFolder(q.rootName).setDescription(tag);

  tag = TAG + ':' + q.owner;
  let folder = find_(q.folder, (id) => DriveApp.getFolderById(id), root.getFolders(), tag);
  if (!folder) folder = root.createFolder(q.folderName).setDescription(tag);
  if (folder.getName() !== q.folderName) folder.setName(q.folderName);

  tag = TAG + ':' + q.owner + ':' + q.year;
  let file = find_(q.file, (id) => DriveApp.getFileById(id), folder.getFiles(), tag);
  let book;
  if (file) {
    book = SpreadsheetApp.openById(file.getId());
  } else {
    book = SpreadsheetApp.create(q.fileName);
    book.setSpreadsheetLocale('lt_LT');
    book.setSpreadsheetTimeZone('Europe/Vilnius');
    file = DriveApp.getFileById(book.getId());
    file.moveTo(folder);
    file.setDescription(tag);
  }
  if (file.getName() !== q.fileName) file.setName(q.fileName);

  const mine = tabs_(book);
  const tabs = {};
  q.tabs.forEach((t) => {
    if (!mine[t.key]) mine[t.key] = newTab_(book, t, q);
    else q.migrate.forEach((m) => migrate_(mine[t.key], m));
    const has = mine[t.key].getMaxColumns(); // Google starts a tab with 26
    if (has < q.cols) mine[t.key].insertColumnsAfter(has, q.cols - has);
    lock_(mine[t.key], q);
    const rows = read_(mine[t.key], book.getSpreadsheetTimeZone(), q.cols);
    tabs[t.key] = { rows: rows, digest: digest_(rows) };
  });
  const blank = book.getSheets().filter((s) => !key_(s) && s.getLastRow() === 0);
  if (blank.length && book.getSheets().length > blank.length) blank.forEach((s) => book.deleteSheet(s));
  arrange_(book, q.tabs.map((t) => mine[t.key]), q.tabs.map((t) => t.title));
  q.tabs.forEach((t) => mine[t.key].setTabColor(t.color));
  return { root: root.getId(), folder: folder.getId(), file: book.getId(), tabs: tabs };
}

function key_(sheet) {
  const m = sheet.getDeveloperMetadata().filter((x) => x.getKey() === TAG);
  return m.length ? m[0].getValue() : '';
}

function tabs_(book) {
  const out = {};
  book.getSheets().forEach((s) => { const k = key_(s); if (k && !out[k]) out[k] = s; });
  return out;
}

/** Gives the apartments' tabs their names and puts them in the given order. Tabs people added stay. */
function arrange_(book, sheets, titles) {
  const ids = sheets.map((s) => s.getSheetId());
  sheets.forEach((s, i) => {
    if (s.getName() === titles[i]) return;
    let title = titles[i];
    let other = book.getSheetByName(title);
    if (other && other.getSheetId() !== s.getSheetId() && ids.indexOf(other.getSheetId()) >= 0) {
      other.setName(title + ' ~' + other.getSheetId()); // it gets its own name in its turn
      other = null;
    }
    for (let n = 2; other && other.getSheetId() !== s.getSheetId(); n++) {
      title = titles[i] + ' (' + n + ')';
      other = book.getSheetByName(title);
    }
    if (s.getName() !== title) s.setName(title);
  });
  const now = book.getSheets().map((s) => s.getSheetId()).filter((id) => ids.indexOf(id) >= 0);
  if (now.join() === ids.join()) return;
  sheets.forEach((s, i) => {
    book.setActiveSheet(s);
    book.moveActiveSheet(i + 1);
  });
}

/** Adds a column to a tab made before it existed; everything to its right moves along. */
function migrate_(sheet, m) {
  if (sheet.getMaxColumns() >= m.col && sheet.getRange(1, m.col, 1, 1).getValues()[0][0] === m.value) {
    sheet.insertColumnBefore(m.before);
  }
}

function newTab_(book, t, q) {
  let title = t.title;
  for (let i = 2; book.getSheetByName(title); i++) title = t.title + ' (' + i + ')';
  const s = book.insertSheet(title, book.getSheets().length);
  s.addDeveloperMetadata(TAG, t.key);
  if (s.getMaxColumns() > q.cols) s.deleteColumns(q.cols + 1, s.getMaxColumns() - q.cols);
  s.setFrozenRows(1);
  return s;
}

/** Editors may write only in q.open. The file's owner may always write anywhere. */
function lock_(s, q) {
  const type = SpreadsheetApp.ProtectionType;
  const whole = s.getProtections(type.SHEET);
  if (whole.some((p) => p.getDescription() === q.lock)) return;
  whole.concat(s.getProtections(type.RANGE)).forEach((p) => {
    if (p.getDescription().indexOf('Pildo programėlė') === 0) p.remove();
  });
  s.showColumns(1, q.cols);
  q.widths.forEach((w, i) => s.setColumnWidth(i + 1, w));
  s.hideColumns(q.cols);
  const lock = s.protect().setDescription(q.lock);
  lock.setUnprotectedRanges([s.getRange(q.open)]);
  lock.removeEditors(lock.getEditors());   // never removes the file's owner, whom this script runs as
  if (lock.canDomainEdit()) lock.setDomainEdit(false);
}

function read_(sheet, tz, cols) {
  const last = sheet.getLastRow();
  if (!last) return [];
  if (sheet.getMaxColumns() < cols) throw new Error('Lentelėje trūksta stulpelių: ' + sheet.getName());
  return sheet.getRange(1, 1, last, cols).getValues().map((row) => row.map((v) =>
    v instanceof Date ? Utilities.formatDate(v, tz, 'yyyy-MM-dd') : v));
}

function digest_(rows) {
  return Utilities.base64Encode(Utilities.computeDigest(Utilities.DigestAlgorithm.MD5, JSON.stringify(rows),
    Utilities.Charset.UTF_8));
}

function write_(q) {
  const book = SpreadsheetApp.openById(q.file);
  const mine = tabs_(book);
  const tz = book.getSpreadsheetTimeZone();
  if (q.tabs.some((t) => !mine[t.key] || digest_(read_(mine[t.key], tz, q.cols)) !== t.digest)) return { changed: true };
  q.tabs.forEach((t) => {
    const s = mine[t.key];
    const n = t.values.length;
    const old = s.getLastRow();
    if (s.getMaxRows() < n) s.insertRowsAfter(s.getMaxRows(), n - s.getMaxRows());
    const area = s.getRange(1, 1, n, q.cols);
    // Formats first: text columns must not turn "01-14" into a date.
    area.setNumberFormats(t.formats);
    area.setValues(t.values);
    area.setBackgrounds(t.colors);
    area.setFontWeights(t.bold.map((b) => Array(q.cols).fill(b ? 'bold' : 'normal')));
    area.setVerticalAlignment('middle');
    s.getRange(1, 1, 1, q.cols).setWrap(true);
    q.wrap.forEach((c) => s.getRange(1, c, n, 1).setWrap(true));
    if (old > n) s.getRange(n + 1, 1, old - n, q.cols).clear();
  });
  SpreadsheetApp.flush();
  return { ok: true };
}

function share_(q) {
  const folder = DriveApp.getFolderById(q.folder);
  if (q.link) folder.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  else folder.setSharing(DriveApp.Access.PRIVATE, DriveApp.Permission.EDIT); // only people added by hand
  return { ok: true };
}
