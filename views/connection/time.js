export function formatRelativeTime(epochSeconds, fallbackDay) {
  if (typeof epochSeconds === "number" && Number.isFinite(epochSeconds) && epochSeconds > 0) {
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - epochSeconds));
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (typeof fallbackDay === "string" && fallbackDay.length >= 10) {
      return fallbackDay.slice(5).replace("-", "/");
    }
    return `${Math.floor(diff / 86400)} 天前`;
  }
  if (typeof fallbackDay === "string" && fallbackDay.length >= 10) {
    return fallbackDay.slice(5).replace("-", "/");
  }
  return "—";
}
