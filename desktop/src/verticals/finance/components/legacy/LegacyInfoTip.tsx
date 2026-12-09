import { useEffect, useId, useRef, useState } from "react";
import { HelpCircle } from "lucide-react";
import { cn } from "@/lib/utils";

interface Props {
  /** 客观口径定义或白话解释（仅陈述事实与算法，不含预测或投资建议） */
  text: string;
  title?: string;
  /** 控制是否渲染（如页面提供「小白读法提示」总开关时使用） */
  visible?: boolean;
  className?: string;
}

/**
 * 轻量复用「?」解释气泡：支持悬停与点击展开，支持键盘 Escape 与外部点击关闭。
 */
export function LegacyInfoTip({ text, title, visible = true, className }: Props) {
  const [open, setOpen] = useState(false);
  const [hover, setHover] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!visible) return null;
  const shown = open || hover;

  return (
    <span
      ref={wrapRef}
      className={cn("relative inline-flex items-center align-middle", className)}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
    >
      <button
        type="button"
        aria-label={title ? `查看「${title}」口径说明` : "查看指标口径说明"}
        aria-expanded={shown}
        aria-describedby={shown ? id : undefined}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        className="inline-flex h-4 w-4 items-center justify-center rounded-full text-muted-foreground/70 transition-colors hover:bg-muted hover:text-foreground focus:outline-none focus:ring-1 focus:ring-primary/50"
      >
        <HelpCircle className="h-3.5 w-3.5" />
      </button>
      {shown && (
        <span
          id={id}
          role="tooltip"
          className="absolute bottom-full left-1/2 z-50 mb-1.5 w-64 -translate-x-1/2 rounded-lg border border-border bg-card px-2.5 py-2 text-left text-[11px] font-normal leading-4 text-foreground shadow-lg"
        >
          {title && <span className="mb-1 block font-semibold text-foreground">{title}</span>}
          <span className="block whitespace-normal text-muted-foreground">{text}</span>
        </span>
      )}
    </span>
  );
}
