export function formatChange(change: number): string {
  return change > 0 ? `+${change}` : `${change}`;
}

export function changeColor(change: number): string {
  if (change > 0) return "text-green-600";
  if (change < 0) return "text-red-600";
  return "text-gray-500";
}
