function doPost(event) {
  try {
    const request = JSON.parse(event.postData.contents);
    const email = String(request.email || "").trim().toLowerCase();
    const license = String(request.license || "").trim().toLowerCase();
    if (!email || !license) {
      return response({ active: false, message: "Enter the license email and key." });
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
    };
    if (Object.values(columns).some((column) => column < 0)) {
      return response({
        active: false,
        message: "Add the Name, Email, License, StartDate, EndDate, and Status headers.",
      });
    }

    const matches = values.slice(1).filter((row) =>
      String(row[columns.email]).trim().toLowerCase() === email
      && String(row[columns.license]).trim().toLowerCase() === license
    );
    if (matches.length !== 1) {
      return response({ active: false, message: "License or email was not found." });
    }

    const row = matches[0];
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

    return response({
      active: true,
      message: "License active.",
      name: String(row[columns.name] || "").trim(),
      endDate: endDate,
    });
  } catch (error) {
    return response({ active: false, message: "License verification failed." });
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
