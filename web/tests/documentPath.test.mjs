import assert from "node:assert/strict";
import test from "node:test";
import { parseDocumentPath } from "../src/documentPath.ts";

test("accept a copied or plain Windows path and preserve its filename", () => {
  const path = String.raw`C:\example\documents\通信 系统.pdf`;
  assert.equal(parseDocumentPath('  "' + path + '"  '), path);
  assert.equal(parseDocumentPath(path), path);
  assert.throws(() => parseDocumentPath('"' + path), /引号不完整/);
  assert.throws(() => parseDocumentPath('""'), /完整文件路径/);
});
