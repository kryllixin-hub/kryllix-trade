function doPost(event) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(10000);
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
    let lastCheckColumn = headers.indexOf("lastcheck");
    if (lastCheckColumn < 0) {
      lastCheckColumn = headers.length;
      sheet.getRange(1, lastCheckColumn + 1).setValue("LastCheck");
      headers.push("lastcheck");
    }
    let currentVersionColumn = headers.indexOf("currentversion");
    if (currentVersionColumn < 0) {
      currentVersionColumn = headers.length;
      sheet.getRange(1, currentVersionColumn + 1).setValue("currentVersion");
    }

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
    if (assignedMachineId && assignedMachineId !== machineId && !activate) {
      return response({
        active: false,
        message: "This license has been used on another machine. Activate it here to transfer the license.",
      });
    }
    if (assignedMachineId !== machineId) {
      sheet.getRange(index + 2, columns.machineId + 1).setValue(machineId);
    }

    return response({
      active: true,
      message: assignedMachineId && assignedMachineId !== machineId
        ? "License activated on this machine. The previous machine will be deactivated."
        : "License active.",
      name: String(row[columns.name] || "").trim(),
      endDate: endDate,
    });
  } catch (error) {
    return response({ active: false, message: "License verification failed." });
  } finally {
    if (lock.hasLock()) lock.releaseLock();
  }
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

function response(data) {
  return ContentService
    .createTextOutput(JSON.stringify(data))
    .setMimeType(ContentService.MimeType.JSON);
}
