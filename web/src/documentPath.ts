/** Explorer's “Copy as path” wraps the actual filename in ASCII double quotes. */
export function parseDocumentPath(input: string): string {
  const value = input.trim();
  if (value.startsWith('"') !== value.endsWith('"')) {
    throw new Error("路径引号不完整，请重新复制完整文件路径。");
  }
  const path = value.startsWith('"') ? value.slice(1, -1) : value;
  if (!path.trim()) throw new Error("请输入完整文件路径。");
  return path;
}
