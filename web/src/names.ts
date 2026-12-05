// The name of a copy: "Trend (copy)", then "Trend (copy 2)", never "Trend (copy) (copy)"
export function copyName(name: string, taken: string[]): string {
  const base = name.replace(/ \(copy(?: \d+)?\)$/, "");
  const used = new Set(taken);
  if (!used.has(`${base} (copy)`)) return `${base} (copy)`;
  let n = 2;
  while (used.has(`${base} (copy ${n})`)) n++;
  return `${base} (copy ${n})`;
}
