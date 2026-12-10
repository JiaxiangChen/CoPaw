const formatFixed = (value: number) => value.toFixed(2);

export const formatListDuration = (durationUs: number | null) =>
  durationUs == null ? "—" : formatFixed(durationUs / 1_000_000);

export const formatListTokens = (
  input: number | null,
  output: number | null,
) => {
  if (input == null || output == null) return "—";

  const total = input + output;
  if (total >= 1_000_000) return `${formatFixed(total / 1_000_000)}M`;
  if (total >= 1_000) return `${formatFixed(total / 1_000)}K`;
  return formatFixed(total);
};
