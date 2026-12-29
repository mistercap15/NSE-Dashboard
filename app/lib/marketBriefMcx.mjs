// Narrow server-side read of the existing MCX trade history. Never call
// /status (which can initialize the worker), or any trading/control endpoint.
export function validTradeDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(value + "T00:00:00Z");
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

const textFields = ["contract", "symbol", "side", "exit_reason", "entered_at", "exited_at"];
const numberFields = ["lots", "entry_price", "exit_price", "stop_price", "target_price", "gross_pnl", "costs", "net_pnl"];
const cleanText = value => typeof value === "string" && value.length <= 100 ? value : null;
const cleanNumber = value => typeof value === "number" && Number.isFinite(value) ? value : null;

export async function readMcxTradeResults(date, {fetcher = fetch, base = process.env.MCX_DROPLET_URL, secret = process.env.MCX_API_SECRET} = {}) {
  if (!validTradeDate(date) || !base || !secret) throw Error("MCX read unavailable");
  const origin = new URL(base);
  if (origin.protocol !== "https:" || origin.username || origin.password || origin.pathname !== "/" || origin.search || origin.hash) {
    throw Error("MCX read unavailable");
  }
  const url = new URL("/api/mcx/trades", origin).href;
  const response = await fetcher(url, {
    method: "GET",
    headers: {Accept: "application/json", Authorization: "Bearer " + secret},
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw Error("MCX read unavailable");
  const raw = await response.text();
  if (raw.length > 2_000_000) throw Error("MCX read unavailable");
  const data = JSON.parse(raw);
  if (!Array.isArray(data?.trades)) throw Error("MCX read unavailable");
  const rows = data.trades.filter(row => row?.session_date === date);
  // Fail closed rather than silently truncate a day's records or mislabel mode.
  if (rows.length > 100 || rows.some(row => row.mode !== "PAPER" && row.mode !== "LIVE")) throw Error("MCX read unavailable");
  const paper = [], live = [];
  for (const row of rows) {
    const clean = {mode: row.mode, session_date: date};
    for (const key of textFields) clean[key] = cleanText(row[key]);
    for (const key of numberFields) clean[key] = cleanNumber(row[key]);
    (row.mode === "PAPER" ? paper : live).push(clean);
  }
  return { sessionDate: date, paper, live };
}
