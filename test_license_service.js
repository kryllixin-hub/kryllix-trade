const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "static", "license-service.gs"), "utf8");
const requiredHeaders = [
  "Name", "Email", "License", "StartDate", "EndDate", "Status", "MachineID",
];
const machineId = "b".repeat(32);

function service(extraHeaders = [], extraValues = [], status = "ACTIVE", options = {}) {
  const rows = [
    [...requiredHeaders, ...extraHeaders],
    ["Test", "test@example.com", "test-key", "2020-01-01", "2099-12-31", status,
      machineId, ...extraValues],
  ];
  const formats = new Map();
  let maxColumns = options.maxColumns ?? 26;
  const sheet = {
    getDataRange: () => ({ getValues: () => rows.map((row) => row.slice()) }),
    getMaxColumns: () => maxColumns,
    insertColumnsAfter(after, count) { maxColumns += count; },
    getRange(row, column) {
      if (options.failWrites) throw new Error(options.failWrites);
      if (column > maxColumns) {
        throw new Error("The coordinates of the range are outside the dimensions of the sheet.");
      }
      return {
        getValue() { return options.cellValue ?? rows[row - 1][column - 1]; },
        setValue(value) { rows[row - 1][column - 1] = value; return this; },
        setNumberFormat(format) { formats.set(`${row}:${column}`, format); return this; },
      };
    },
  };
  const context = {
    Date,
    LockService: {
      getScriptLock: () => {
        const lock = {
          held: false,
          waitLock() {
            if (options.lockBusy) {
              throw new Error("Lock timeout: another process was holding the lock for too long.");
            }
            lock.held = true;
          },
          hasLock: () => lock.held,
          releaseLock() { lock.held = false; },
        };
        context.lastLock = lock;
        return lock;
      },
    },
    SpreadsheetApp: {
      flush() {},
      getActiveSpreadsheet: () => ({
        getActiveSheet: () => sheet,
        getSpreadsheetTimeZone: () => "UTC",
        getSpreadsheetLocale: () => "en_US",
      }),
    },
    CacheService: { getScriptCache: () => ({ get: () => null, put() {} }) },
    PropertiesService: { getScriptProperties: () => ({ getProperty: () => "" }) },
    Utilities: { formatDate: (value) => value.toISOString().slice(0, 10) },
    ContentService: {
      MimeType: { JSON: "application/json" },
      createTextOutput: (text) => ({ setMimeType: () => JSON.parse(text) }),
    },
  };
  runInNewContext(source, context);
  return {
    rows,
    formats,
    context,
    check(extra = {}) {
      return context.doPost({ postData: { contents: JSON.stringify({
        email: "test@example.com", license: "test-key", machine_id: machineId, ...extra,
      }) } });
    },
  };
}

test("adds distinct LastCheck/currentVersion columns and updates both on each check", () => {
  const app = service();
  assert.equal(app.check({ currentVersion: "1.2.3" }).active, true);
  assert.deepEqual(app.rows[0].slice(-2), ["LastCheck", "currentVersion"]);
  assert.ok(app.rows[1][7] instanceof Date);
  assert.equal(app.rows[1][8], "1.2.3");
  assert.equal(app.formats.get("2:9"), "@");
  assert.equal(app.check({ currentVersion: "1.2.4" }).active, true);
  assert.equal(app.rows[1][8], "1.2.4");
  assert.equal(app.rows[0].length, 9);
});

test("reuses existing case-insensitive columns, even for an inactive matched license", () => {
  const app = service(["CURRENTVERSION", "LASTCHECK"], ["1.0", null], "INACTIVE");
  assert.equal(app.check({ currentVersion: "2.0.0" }).active, false);
  assert.equal(app.rows[1][7], "2.0.0");
  assert.ok(app.rows[1][8] instanceof Date);
  assert.equal(app.rows[0].length, 9);
});

test("older clients preserve the recorded version and unmatched licenses do not update it", () => {
  const app = service(["LastCheck", "currentVersion"], [null, "1.2.3"]);
  assert.equal(app.check().active, true);
  assert.equal(app.rows[1][8], "1.2.3");
  const lastCheck = app.rows[1][7];
  assert.equal(app.check({ license: "wrong", currentVersion: "2.0.0" }).active, false);
  assert.equal(app.rows[1][7], lastCheck);
  assert.equal(app.rows[1][8], "1.2.3");
});

test("a supplied spreadsheet formula is stored as text", () => {
  const app = service();
  app.check({ currentVersion: "=1+1" });
  assert.equal(app.rows[1][8], "'=1+1");
});
test("widens a sheet trimmed to its used columns before adding LastCheck/currentVersion", () => {
  const app = service([], [], "ACTIVE", { maxColumns: 7 });
  assert.equal(app.check({ currentVersion: "1.2.3" }).active, true);
  assert.deepEqual(app.rows[0].slice(-2), ["LastCheck", "currentVersion"]);
  assert.equal(app.rows[1][8], "1.2.3");
});

test("an unexpected error reports its reason instead of a bare failure", () => {
  const app = service(["LastCheck", "currentVersion"], [null, null], "ACTIVE",
    { failWrites: "You do not have permission to edit this range." });
  const result = app.check({ currentVersion: "1.2.3" });
  assert.equal(result.active, false);
  assert.equal(result.message,
    "License verification failed: You do not have permission to edit this range.");
  assert.ok(!result.message.includes("test-key"));
});

test("an update check frees the lock before it calls GitHub", () => {
  const app = service(["LastCheck", "currentVersion"], [null, null]);
  let heldDuringGithub = null;
  app.context.PropertiesService = { getScriptProperties: () => ({
    getProperty(name) {
      heldDuringGithub = app.context.lastLock.held;
      return name === "GITHUB_TOKEN" ? "" : "";
    },
  }) };
  const result = app.check({ action: "update_check" });
  assert.equal(result.active, true);
  assert.equal(heldDuringGithub, false);
  assert.equal(app.context.lastLock.held, false);
});

test("a routine check needs no lock, so a busy lock cannot fail it", () => {
  const app = service(["LastCheck", "currentVersion"], [null, null], "ACTIVE", { lockBusy: true });
  assert.equal(app.check({ currentVersion: "1.2.3" }).active, true);
  assert.equal(app.check({ activate: true }).active, true);
});

test("moving a license to another machine still needs Activate and the lock", () => {
  const other = "c".repeat(32);
  const app = service(["LastCheck", "currentVersion"], [null, null]);
  assert.equal(app.check({ machine_id: other }).active, false);
  assert.equal(app.rows[1][6], machineId);
  assert.match(app.check({ machine_id: other, activate: true }).message, /previous machine/);
  assert.equal(app.rows[1][6], other);
  assert.equal(app.context.lastLock.held, false);
  const busy = service(["LastCheck", "currentVersion"], [null, null], "ACTIVE", { lockBusy: true });
  assert.equal(busy.check({ machine_id: other, activate: true }).active, false);
  assert.equal(busy.rows[1][6], machineId);
});

test("a machine that loses the race for an unclaimed license is refused", () => {
  const app = service(["LastCheck", "currentVersion"], [null, null], "ACTIVE",
    { cellValue: "c".repeat(32) });
  app.rows[1][6] = "";
  assert.equal(app.check().active, false);
  assert.equal(app.rows[1][6], "");
});
