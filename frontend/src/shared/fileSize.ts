/** A file size in the unit that reads best: "123 B", "1 KB", "44.1 KB", "2.5 MB". */
export function formatFileSize(bytes: number): string {
  if (bytes < 1000) {
    return `${bytes} B`;
  }
  const kilobytes = bytes / 1024;
  const [value, unit] = kilobytes < 1000 ? [kilobytes, "KB"] : [kilobytes / 1024, "MB"];
  return `${Number(value.toFixed(1))} ${unit}`;
}
