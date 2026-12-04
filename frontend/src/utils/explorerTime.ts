import type { ExplorerTimeZone } from "../settings/userSettings";

const pad = (value: number) => String(value).padStart(2, "0");

/** The local time zone's offset from UTC, such as "UTC+01:00". */
export const localUtcOffset = (at: Date = new Date()): string => {
  const minutes = -at.getTimezoneOffset();
  const sign = minutes < 0 ? "−" : "+";
  const abs = Math.abs(minutes);
  return `UTC${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
};

// Use a fixed-width, locale-independent timestamp so Explorer rows remain easy
// to compare and month names cannot be truncated.
export const formatExplorerTime = (
  timestamp: Date | undefined,
  zone: ExplorerTimeZone,
  seconds = false,
): string => {
  if (!timestamp || Number.isNaN(timestamp.getTime())) return "";
  const utc = zone === "utc";
  const date = [
    utc ? timestamp.getUTCFullYear() : timestamp.getFullYear(),
    pad((utc ? timestamp.getUTCMonth() : timestamp.getMonth()) + 1),
    pad(utc ? timestamp.getUTCDate() : timestamp.getDate()),
  ].join("-");
  const hours = utc ? timestamp.getUTCHours() : timestamp.getHours();
  const minutes = utc ? timestamp.getUTCMinutes() : timestamp.getMinutes();
  const time = `${pad(hours)}:${pad(minutes)}`;
  if (!seconds) return `${date} ${time}`;
  const secs = utc ? timestamp.getUTCSeconds() : timestamp.getSeconds();
  return `${date} ${time}:${pad(secs)}`;
};

/** Format both UTC and local time for the Explorer tooltip. */
export const explorerTimeTooltip = (timestamp: Date | undefined): string | undefined => {
  if (!timestamp || Number.isNaN(timestamp.getTime())) return undefined;
  return [
    `${formatExplorerTime(timestamp, "utc", true)} UTC`,
    `${formatExplorerTime(timestamp, "local", true)} local time (${localUtcOffset(timestamp)})`,
  ].join("\n");
};
