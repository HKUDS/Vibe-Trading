/**
 * Four-digit year upper bounds for HTML `<input type="date">` and
 * `<input type="datetime-local">` controls.
 *
 * Without a 4-digit `max`, Chromium/WebKit allows typing up to 6 digits in the
 * year segment (e.g. typing `20260101` produces `202601/01/01`) instead of
 * advancing to the month field after 4 year digits.
 */
export const MAX_ISO_DATE = "9999-12-31";
export const MAX_ISO_DATETIME = "9999-12-31T23:59";
