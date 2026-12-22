function doPost(event) {
  if (!event || !event.postData) {
    // Pressing Run on doPost in the Apps Script editor sends no request.
    console.log("doPost runs only when the app calls the Web App URL. Deploy a new version, then use Activate in the app.");
    return response({ active: false, message: "No request received. Use Activate in the app." });
  }
  // Every running copy checks once a minute, so a routine check takes no lock. The lock is
  // only for the rare writes that two requests could collide on (see withLock).
  const lock = LockService.getScriptLock();
  try {
    const request = JSON.parse(event.postData.contents);
    const email = String(request.email || "").trim().toLowerCase();
    const license = String(request.license || "").trim().toLowerCase();
    const machineId = String(request.machine_id || "").trim().toLowerCase();
    const activate = request.activate === true;
    const currentVersion = String(request.currentVersion || "").trim();
    if (!email || !license) {
      return response({ active: false, message: "Enter the license email and key." });
    }
    if (!/^[a-f0-9]{32}$/.test(machineId)) {
      return response({ active: false, message: "Update the app to enable machine-bound licensing." });
    }

    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = spreadsheet.getActiveSheet();
    const values = sheet.getDataRange().getValues();
    if (values.length < 2) {
      return response({ active: false, message: "No licenses are configured." });
    }

    const headers = values[0].map((value) => String(value).trim().toLowerCase());
    const columns = {
      name: headers.indexOf("name"),
      email: headers.indexOf("email"),
      license: headers.indexOf("license"),
      startDate: headers.indexOf("startdate"),
      endDate: headers.indexOf("enddate"),
      status: headers.indexOf("status"),
      machineId: headers.indexOf("machineid"),
    };
    if (Object.values(columns).some((column) => column < 0)) {
      return response({
        active: false,
        message: "Add the Name, Email, License, StartDate, EndDate, Status, and MachineID headers.",
      });
    }
    const lastCheckColumn = ensureColumn(lock, sheet, headers, "LastCheck");
    const currentVersionColumn = ensureColumn(lock, sheet, headers, "currentVersion");

    const matches = values.slice(1).map((row, index) => ({ row, index })).filter(({ row }) =>
      String(row[columns.email]).trim().toLowerCase() === email
      && String(row[columns.license]).trim().toLowerCase() === license
    );
    if (matches.length !== 1) {
      return response({ active: false, message: "License or email was not found." });
    }

    const { row, index } = matches[0];
    sheet.getRange(index + 2, lastCheckColumn + 1)
      .setValue(new Date())
      .setNumberFormat("yyyy-MM-dd HH:mm:ss");
    if (currentVersion) {
      sheet.getRange(index + 2, currentVersionColumn + 1)
        .setNumberFormat("@")
        .setValue(/^[=+\-@]/.test(currentVersion) ? "'" + currentVersion : currentVersion);
    }
    if (String(row[columns.status]).trim().toUpperCase() !== "ACTIVE") {
      return response({ active: false, message: "This license has been deactivated." });
    }

    const timezone = spreadsheet.getSpreadsheetTimeZone();
    const locale = spreadsheet.getSpreadsheetLocale();
    const today = Utilities.formatDate(new Date(), timezone, "yyyy-MM-dd");
    const startDate = dateValue(row[columns.startDate], timezone, locale);
    const endDate = dateValue(row[columns.endDate], timezone, locale);
    if (!startDate || !endDate) {
      return response({
        active: false,
        message: "Enter StartDate and EndDate as valid dates or YYYY-MM-DD values.",
      });
    }
    if (today < startDate) {
      return response({ active: false, message: `This license starts on ${startDate}.` });
    }
    if (today > endDate) {
      return response({ active: false, message: `This license expired on ${endDate}.` });
    }

    const assignedMachineId = String(row[columns.machineId] || "").trim().toLowerCase();
    const otherMachine = {
      active: false,
      message: "This license has been used on another machine. Activate it here to transfer the license.",
    };
    if (assignedMachineId && assignedMachineId !== machineId && !activate) {
      return response(otherMachine);
    }
    let previousMachineId = assignedMachineId;
    if (assignedMachineId !== machineId) {
      // Read the cell again inside the lock: another machine may have just claimed it.
      previousMachineId = withLock(lock, () => {
        const cell = sheet.getRange(index + 2, columns.machineId + 1);
        const current = String(cell.getValue() || "").trim().toLowerCase();
        if (current !== machineId && (!current || activate)) cell.setValue(machineId);
        return current;
      });
      if (previousMachineId && previousMachineId !== machineId && !activate) {
        return response(otherMachine);
      }
    }

    // App updates: only for an active license on its own machine. The GitHub token never
    // leaves this script (Project Settings > Script properties: GITHUB_TOKEN, RELEASES_REPO).
    if (request.action === "update_check" || request.action === "update_download") {
      try {
        return request.action === "update_check"
          ? response({ active: true, message: "License active.", update: latestRelease() })
          : response({ active: true, message: "License active.", download_url: releaseDownloadUrl(request.asset_id) });
      } catch (error) {
        return response({ active: false, message: "Could not read updates from GitHub. Check GITHUB_TOKEN and RELEASES_REPO." });
      }
    }

    return response({
      active: true,
      message: previousMachineId && previousMachineId !== machineId
        ? "License activated on this machine. The previous machine will be deactivated."
        : "License active.",
      name: String(row[columns.name] || "").trim(),
      endDate: endDate,
    });
  } catch (error) {
    // The reason shows in the app and in Apps Script > Executions, so a broken sheet or
    // deployment can be fixed without guessing. Error texts never contain the license key.
    const reason = String((error && error.message) || error || "unknown error").slice(0, 160);
    console.error(`License check failed: ${reason}`);
    return response({ active: false, message: `License verification failed: ${reason}` });
  }
}

// Runs one short sheet change alone. Flushes before releasing so the next holder sees it.
function withLock(lock, work) {
  lock.waitLock(10000);
  try {
    const result = work();
    SpreadsheetApp.flush();
    return result;
  } finally {
    lock.releaseLock();
  }
}

// Finds a header (case-insensitive) or adds it after the last header. A sheet trimmed to
// exactly its used columns has no room for a new one, so widen it first; writing outside
// the sheet's grid throws "The coordinates of the range are outside the dimensions".
function ensureColumn(lock, sheet, headers, title) {
  const name = title.toLowerCase();
  const existing = headers.indexOf(name);
  if (existing >= 0) return existing;
  return withLock(lock, () => {
    // Another request may have added it since the sheet was read.
    const latest = sheet.getDataRange().getValues()[0].map((value) => String(value).trim().toLowerCase());
    headers.splice(0, headers.length, ...latest);
    const added = headers.indexOf(name);
    if (added >= 0) return added;
    const column = headers.length;
    if (typeof sheet.getMaxColumns === "function" && sheet.getMaxColumns() < column + 1) {
      sheet.insertColumnsAfter(sheet.getMaxColumns(), column + 1 - sheet.getMaxColumns());
    }
    sheet.getRange(1, column + 1).setValue(title);
    headers.push(name);
    return column;
  });
}

function dateValue(value, timezone, locale) {
  if (value instanceof Date && !Number.isNaN(value.getTime())) {
    return Utilities.formatDate(value, timezone, "yyyy-MM-dd");
  }
  if (typeof value !== "string") return "";

  const text = value.trim();
  let year;
  let month;
  let day;
  let parts = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (parts) {
    [, year, month, day] = parts;
  } else {
    parts = text.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$/);
    if (!parts) return "";
    const first = Number(parts[1]);
    const second = Number(parts[2]);
    const usLocale = /^en[_-](US|PH)$/i.test(locale);
    const dayFirst = first > 12 || (second <= 12 && !usLocale);
    day = dayFirst ? parts[1] : parts[2];
    month = dayFirst ? parts[2] : parts[1];
    year = parts[3];
  }

  const numbers = [Number(year), Number(month), Number(day)];
  const parsed = new Date(Date.UTC(numbers[0], numbers[1] - 1, numbers[2]));
  if (
    parsed.getUTCFullYear() !== numbers[0]
    || parsed.getUTCMonth() + 1 !== numbers[1]
    || parsed.getUTCDate() !== numbers[2]
  ) {
    return "";
  }
  return `${String(numbers[0]).padStart(4, "0")}-${String(numbers[1]).padStart(2, "0")}-${String(numbers[2]).padStart(2, "0")}`;
}

function githubSettings() {
  const properties = PropertiesService.getScriptProperties();
  const token = String(properties.getProperty("GITHUB_TOKEN") || "").trim();
  const repo = String(properties.getProperty("RELEASES_REPO") || "").trim();
  return token && /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo) ? { token, repo } : null;
}

function githubFetch(settings, path, options) {
  const extra = options || {};
  return UrlFetchApp.fetch(`https://api.github.com/repos/${settings.repo}${path}`, {
    muteHttpExceptions: true,
    followRedirects: extra.followRedirects !== false,
    headers: {
      Authorization: `Bearer ${settings.token}`,
      "X-GitHub-Api-Version": "2022-11-28",
      Accept: extra.accept || "application/vnd.github+json",
    },
  });
}

// Newest PUBLISHED release (GitHub's "latest" never returns drafts or pre-releases).
// Cached for 10 minutes so many copies checking at once make one GitHub call.
function latestRelease() {
  const cache = CacheService.getScriptCache();
  const cached = cache.get("latest-release");
  if (cached) return JSON.parse(cached);
  const settings = githubSettings();
  if (!settings) return null;
  const reply = githubFetch(settings, "/releases/latest");
  if (reply.getResponseCode() === 404) {
    cache.put("latest-release", "null", 600);
    return null;
  }
  if (reply.getResponseCode() !== 200) throw new Error(`GitHub answered ${reply.getResponseCode()}`);
  const release = JSON.parse(reply.getContentText());
  const asset = (release.assets || []).find((item) =>
    /^KryllixTrade-Setup-.*\.exe$/i.test(String(item.name || "")));
  const digest = String((asset && asset.digest) || "");
  const update = {
    version: String(release.tag_name || "").replace(/^[vV]/, ""),
    title: String(release.name || ""),
    notes: String(release.body || "").slice(0, 4000),
    published_at: release.published_at || "",
    asset_id: asset ? String(asset.id) : "",
    file_name: asset ? String(asset.name) : "",
    size: asset ? Number(asset.size) : 0,
    sha256: digest.indexOf("sha256:") === 0 ? digest.slice(7) : "",
  };
  cache.put("latest-release", JSON.stringify(update), 600);
  return update;
}

// A short-lived signed download link for the latest release's installer only.
function releaseDownloadUrl(assetId) {
  const settings = githubSettings();
  const latest = latestRelease();
  if (!settings || !latest || !latest.asset_id || String(assetId) !== latest.asset_id) return "";
  const reply = githubFetch(settings, `/releases/assets/${latest.asset_id}`, {
    followRedirects: false,
    accept: "application/octet-stream",
  });
  const headers = reply.getHeaders();
  return String(headers.Location || headers.location || "");
}

function response(data) {
  return ContentService
    .createTextOutput(JSON.stringify(data))
    .setMimeType(ContentService.MimeType.JSON);
}
