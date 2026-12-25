import { useState, useEffect, useRef } from "react";
type Row = Record<string, any>;
const base = "/api/studio/tasks";
const storage = "cheminvest.studio.session";
function session() {
  const token = localStorage.getItem(storage) || crypto.randomUUID();
  localStorage.setItem(storage, token);
  return { "X-Session-Id": token, "Content-Type": "application/json" };
}
async function json(url: string, body?: Row) {
  const res = await fetch(base + url, {
    headers: session(),
    method: body ? "POST" : "GET",
    body: body ? JSON.stringify(body) : undefined,
  });
  const obj = await res.json();
  if (!res.ok)
    throw Error(
      typeof obj.detail === "string"
        ? obj.detail
        : "任务请求失败，请核对预算和期间",
    );
  return obj;
}
const active = (row: Row) => ["queued", "running"].includes(row.status);
export function useResearchJobs(company: string) {
  const [jobs, setJobs] = useState<Row[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const lock = useRef(false);
  function merge(job: Row) {
    setJobs((rows) => {
      const old = rows.find((r) => r.id === job.id);
      if (old && old.sequence >= job.sequence) return rows;
      return old
        ? rows.map((r) => (r.id === job.id ? job : r))
        : [job, ...rows];
    });
  }
  useEffect(() => {
    let live = true;
    json("?company=" + encodeURIComponent(company))
      .then((rows) => {
        if (live) rows.reverse().forEach(merge);
      })
      .catch((e) => setError(String(e)));
    return () => {
      live = false;
    };
  }, [company]);
  const ids = jobs
    .filter(active)
    .map((r) => r.id)
    .join(",");
  useEffect(() => {
    const ac = new AbortController();
    async function watch(id: string) {
      while (!ac.signal.aborted) {
        try {
          const r = await fetch(base + "/" + id + "/events/stream", {
            headers: session(),
            signal: ac.signal,
          });
          if (!r.ok) throw Error("进度连接中断");
          const stream = r
            .body!.pipeThrough(new TextDecoderStream())
            .getReader();
          let rest = "";
          while (true) {
            const part = await stream.read();
            if (part.done) break;
            const chunks = (rest + part.value).split("\n\n");
            rest = chunks.pop()!;
            for (const line of chunks) {
              const job = JSON.parse(line.slice(6));
              merge(job);
              if (!active(job)) return;
            }
          }
        } catch {
          if (ac.signal.aborted) return;
        }
        await new Promise((resolve) => setTimeout(resolve, 2000));
        if (ac.signal.aborted) return;
        try {
          const row = await json("/" + id);
          merge(row);
          if (!active(row)) return;
        } catch {
          setError("状态同步失败，请刷新任务列表");
        }
      }
    }
    ids.split(",").filter(Boolean).forEach(watch);
    return () => ac.abort();
  }, [ids]);
  async function submit(payload: Row) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    const key = "studio-request/" + JSON.stringify(payload);
    const request_id = sessionStorage.getItem(key) || crypto.randomUUID();
    sessionStorage.setItem(key, request_id);
    try {
      merge(await json("", { ...payload, request_id }));
      sessionStorage.removeItem(key);
    } catch (e) {
      setError(String(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  async function action(id: string, op: string) {
    try {
      setError("");
      merge(await json("/" + id + "/" + op, {}));
    } catch (e) {
      setError(String(e));
    }
  }
  return { jobs, error, busy: busy || jobs.some(active), submit, action };
}
