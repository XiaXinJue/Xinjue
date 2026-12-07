import assert from "node:assert/strict";
import test from "node:test";
import { reportUrl, sourceText } from "../src/api.ts";

test("原文和报告优先按轮次定位，兼容按消息位置访问的旧链接", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ text: "原文" }));
  const signal = new AbortController().signal;
  for (const [turn, query] of [["turn-2", "turn=turn-2"], [undefined, "message=4"]]) {
    assert.deepEqual(await sourceText("s1", turn, 4, 1, signal), { text: "原文" });
    const [url, options] = fetch.mock.calls.at(-1).arguments;
    assert.equal(url, "/api/sessions/s1/source?" + query + "&item=1");
    assert.equal(options.signal, signal);
    const name = "维修 押金.md";
    assert.equal(reportUrl("s1", name, turn, 4), "/api/sessions/s1/reports/" + encodeURIComponent(name) + "?" + query);
  }
});
