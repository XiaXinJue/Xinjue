export type Mode = "chat" | "work";
export type Read = { path: string; start_line: number; end_line: number };
export type Message = { role: string; text: string; image_id?: string; reasoning_content?: string; annotations?: {url_citation?: {title?: string; url: string}}[]; reads?: Read[]; reports?: string[]; status?: string; mode?: Mode; document_issue?: "output_limit" | "status_explained"; continue_from?: string; turn_id?: string; evidence_unavailable?: boolean; document?: { path: string } };
export type Job = { id: string; status: string; mode: Mode; partial: string; stage: string; done: boolean; error: string };
export type Session = { id: string; continue_from: string | null; mode: Mode; library: string; document: string | null; messages: Message[]; job: Job | null; status: string };
export type Entry = { title?: string; session_id: string; updated_at: string; status: string };

export async function api<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch("/api/" + path, { signal, ...(body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Xinjue-Action": "local" },
    body: JSON.stringify(body)
  }) });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "操作失败，请检查输入。");
  return data;
}

function receiptQuery(turn: string | undefined, message: number) {
  return turn ? "turn=" + encodeURIComponent(turn) : "message=" + message;
}

export function sourceText(sid: string, turn: string | undefined, message: number, item: number, signal: AbortSignal) {
  const query = receiptQuery(turn, message) + "&item=" + item;
  return api<{ text: string }>("sessions/" + sid + "/source?" + query, undefined, signal);
}

export function reportUrl(sid: string, name: string, turn: string | undefined, message: number) {
  return "/api/sessions/" + sid + "/reports/" + encodeURIComponent(name) + "?" + receiptQuery(turn, message);
}
