import { useId, useState } from "react";
import { CalendarDays } from "lucide-react";

export const shanghaiDay = (now = new Date()) =>
  now.toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });

export function validPickerDate(value: string, min?: string, max?: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || (min && value < min) || (max && value > max)) return false;
  const time = Date.parse(value);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}

export function TradingDatePicker({ label, value, min, max = shanghaiDay(), onChange }: {
  label: string; value: string; min?: string; max?: string; onChange: (day: string) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const errorId = useId();
  const commit = () => {
    if (draft === null) return;
    const valid = validPickerDate(draft, min, max);
    setError(!valid);
    if (valid && draft !== value) onChange(draft);
    setDraft(null);
  };
  return <div className="inline-flex items-center gap-1 rounded-md border border-border/60 px-2 py-1 text-xs focus-within:border-primary">
    <span className="relative inline-flex h-5 w-5 items-center justify-center text-muted-foreground">
      <CalendarDays className="h-3.5 w-3.5" aria-hidden="true" />
      <input type="date" aria-label={`${label}，打开日历`} value={value} min={min} max={max}
        className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
        onClick={e => { try { e.currentTarget.showPicker?.(); } catch { /* The browser handles native activation. */ } }}
        onChange={e => {
          if (validPickerDate(e.target.value, min, max)) { setDraft(null); setError(false); onChange(e.target.value); }
        }} />
    </span>
    <input type="text" aria-label={label} placeholder="YYYY-MM-DD" maxLength={10} autoComplete="off" spellCheck={false}
      className="w-[10ch] bg-transparent font-mono tabular-nums text-foreground outline-none"
      aria-describedby={error ? errorId : undefined}
      value={draft ?? value} onChange={e => { setError(false); setDraft(e.target.value); }} onBlur={commit}
      onKeyDown={e => {
        if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur(); }
        if (e.key === "Escape") setDraft(null);
      }} />
    {error && <span id={errorId} role="status" className="text-warning">请输入{min ? `${min} 至 ` : "不晚于 "}{max} 的日期（YYYY-MM-DD）</span>}
  </div>;
}
