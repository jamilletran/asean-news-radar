/**
 * Google Apps Script Web App for ASEAN Cross-Border News Radar Email Tracking
 *
 * Setup:
 * 1. Create a Google Sheet (e.g. "ASEAN Radar Email Analytics").
 * 2. Open Extensions -> Apps Script, paste this entire file, and Save.
 * 3. Click Deploy -> New deployment -> Web app:
 *    - Execute as: Me
 *    - Who has access: Anyone
 * 4. Copy the Web App URL and add it as `EMAIL_TRACKING_WEBHOOK_URL` in:
 *    - Vercel Environment Variables (so /t/o and /t/c log every open & click)
 *    - GitHub Actions Repository Secrets (so Saturday weekly_analytics.yml reads it)
 */

const SHEET_NAME = "EmailEvents";
const HEADERS = ["created_at", "event_type", "email", "slot", "label", "cluster_id", "target_url"];

function _getOrCreateSheet() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(SHEET_NAME);
  if (!sheet) {
    sheet = ss.insertSheet(SHEET_NAME);
    sheet.appendRow(HEADERS);
    sheet.setFrozenRows(1);
  } else if (sheet.getLastRow() === 0) {
    sheet.appendRow(HEADERS);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function doPost(e) {
  try {
    const payload = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    const sheet = _getOrCreateSheet();
    sheet.appendRow([
      payload.created_at || new Date().toISOString(),
      payload.event_type || "",
      payload.email || "",
      payload.slot || "",
      payload.label || "",
      payload.cluster_id || "",
      payload.target_url || ""
    ]);
    return ContentService
      .createTextOutput(JSON.stringify({ ok: true }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService
      .createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function doGet(e) {
  const days = Math.max(1, parseInt((e && e.parameter && e.parameter.days) || "7", 10) || 7);
  const cutoff = new Date(Date.now() - days * 24 * 60 * 60 * 1000);
  const sheet = _getOrCreateSheet();
  const values = sheet.getDataRange().getValues();
  if (values.length <= 1) {
    return ContentService
      .createTextOutput(JSON.stringify({ ok: true, events: [] }))
      .setMimeType(ContentService.MimeType.JSON);
  }

  const events = [];
  for (let i = 1; i < values.length; i++) {
    const row = values[i];
    const ts = String(row[0] || "");
    const parsed = ts ? new Date(ts) : null;
    if (parsed && !isNaN(parsed.getTime()) && parsed < cutoff) {
      continue;
    }
    events.push({
      created_at: ts,
      event_type: String(row[1] || ""),
      email: String(row[2] || ""),
      slot: String(row[3] || ""),
      label: String(row[4] || ""),
      cluster_id: String(row[5] || ""),
      target_url: String(row[6] || "")
    });
  }

  return ContentService
    .createTextOutput(JSON.stringify({ ok: true, events: events }))
    .setMimeType(ContentService.MimeType.JSON);
}
