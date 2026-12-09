"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import { createPortal } from "react-dom";

export interface SelectOption {
  value: string;
  label: string;
  description?: string;
  badge?: string;
}

interface StyledSelectProps {
  name?: string;
  value?: string;
  defaultValue?: string;
  onChange?: (value: string) => void;
  options: SelectOption[];
  size?: "default" | "compact";
  alignMenu?: "match" | "right";
  placeholder?: string;
  className?: string;
}

export function StyledSelect({
  name,
  value,
  defaultValue,
  onChange,
  options,
  size = "default",
  alignMenu = "match",
  placeholder = "Select option...",
  className = "",
}: StyledSelectProps) {
  const isControlled = value !== undefined;
  const [internalValue, setInternalValue] = useState<string>(
    value ?? defaultValue ?? options[0]?.value ?? ""
  );
  const currentValue = isControlled ? value! : internalValue;

  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [menuStyle, setMenuStyle] = useState<{
    top: number;
    left: number;
    width: number;
    maxHeight: number;
  }>({ top: 0, left: 0, width: 220, maxHeight: 260 });

  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setMounted(true);
  }, []);

  const selectedOption =
    options.find((o) => o.value === currentValue) || options[0];

  const updatePosition = useCallback(() => {
    const btn = triggerRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const gap = 6;
    const estHeight = Math.min(272, options.length * (size === "compact" ? 34 : 56) + 12);
    const measuredHeight = menuRef.current ? Math.min(272, menuRef.current.scrollHeight) : estHeight;
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    const openUpward = spaceBelow < Math.min(measuredHeight, 180) && spaceAbove > spaceBelow;

    const availHeight = openUpward
      ? Math.max(120, Math.min(272, spaceAbove - gap))
      : Math.max(120, Math.min(272, spaceBelow - gap));

    const menuHeight = Math.min(measuredHeight, availHeight);
    const top = openUpward ? rect.top - menuHeight - gap : rect.bottom + gap;

    const minCompactWidth = Math.max(rect.width, 150);
    const width = size === "compact" ? minCompactWidth : rect.width;
    const left =
      alignMenu === "right"
        ? Math.max(8, rect.right - width)
        : Math.min(rect.left, window.innerWidth - width - 8);

    setMenuStyle({ top, left, width, maxHeight: availHeight });
  }, [options.length, size, alignMenu]);

  useEffect(() => {
    if (!open) return;
    updatePosition();
    const rafId = requestAnimationFrame(updatePosition);
    const handleOutside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        menuRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    const handleReposition = () => updatePosition();

    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleKey);
    window.addEventListener("scroll", handleReposition, true);
    window.addEventListener("resize", handleReposition);
    return () => {
      cancelAnimationFrame(rafId);
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleKey);
      window.removeEventListener("scroll", handleReposition, true);
      window.removeEventListener("resize", handleReposition);
    };
  }, [open, updatePosition]);

  const selectValue = (nextVal: string) => {
    if (!isControlled) {
      setInternalValue(nextVal);
    }
    onChange?.(nextVal);
    setOpen(false);
    triggerRef.current?.focus();
  };

  const isCompact = size === "compact";

  return (
    <div className={`relative ${className}`}>
      {name && <input type="hidden" name={name} value={currentValue} />}

      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className={
          isCompact
            ? `h-7 bg-surface border text-[10px] font-mono rounded-[6px] px-2.5 inline-flex items-center justify-between gap-1.5 transition-colors cursor-pointer focus:outline-none ${
                open
                  ? "border-primary text-foreground ring-1 ring-primary"
                  : "border-border-base text-secondary hover:border-border-hover hover:text-foreground"
              }`
            : `w-full h-10 bg-surface border px-3 text-xs sm:text-sm font-sans text-foreground rounded-[8px] flex items-center justify-between gap-2 transition-all cursor-pointer focus:outline-none ${
                open
                  ? "border-primary ring-1 ring-primary"
                  : "border-border-base hover:border-border-hover"
              }`
        }
      >
        <span className="truncate text-left">
          {selectedOption ? selectedOption.label : placeholder}
        </span>
        <span
          className={`material-symbols-outlined shrink-0 text-secondary transition-transform duration-150 ${
            isCompact ? "text-[14px]" : "text-[18px]"
          } ${open ? "rotate-180 text-primary" : ""}`}
        >
          expand_more
        </span>
      </button>

      {open &&
        mounted &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            style={{
              position: "fixed",
              top: `${menuStyle.top}px`,
              left: `${menuStyle.left}px`,
              width: `${menuStyle.width}px`,
              maxHeight: `${menuStyle.maxHeight}px`,
            }}
            className={`z-[250] bg-surface border border-border-base shadow-2xl overflow-y-auto custom-scrollbar ${
              isCompact
                ? "rounded-[8px] p-1 space-y-0.5"
                : "rounded-[12px] p-1.5 space-y-1"
            }`}
          >
            {options.map((opt) => {
              const isSelected = opt.value === currentValue;
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => selectValue(opt.value)}
                  className={
                    isCompact
                      ? `w-full text-left px-2.5 py-1.5 rounded-[6px] flex items-center justify-between gap-2 text-[11px] font-mono transition-colors cursor-pointer ${
                          isSelected
                            ? "bg-primary/10 text-primary border border-primary/25 font-semibold"
                            : "text-secondary hover:text-foreground hover:bg-surface-container border border-transparent"
                        }`
                      : `w-full text-left px-3 py-2 rounded-[8px] flex items-center justify-between gap-3 transition-colors cursor-pointer group ${
                          isSelected
                            ? "bg-primary/10 border border-primary/30"
                            : "bg-transparent hover:bg-surface-container border border-transparent hover:border-border-base/80"
                        }`
                  }
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 min-w-0">
                      <span
                        className={
                          isCompact
                            ? "truncate"
                            : `font-sans font-medium text-xs sm:text-[13px] truncate ${
                                isSelected
                                  ? "text-primary"
                                  : "text-foreground group-hover:text-primary transition-colors"
                              }`
                        }
                      >
                        {opt.label}
                      </span>
                      {!isCompact && opt.badge && (
                        <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-surface-container border border-border-base text-secondary shrink-0">
                          {opt.badge}
                        </span>
                      )}
                    </div>
                    {!isCompact && opt.description && (
                      <span className="font-sans text-[11px] text-secondary leading-tight block mt-0.5">
                        {opt.description}
                      </span>
                    )}
                  </div>
                  {isSelected && (
                    <span
                      className={`material-symbols-outlined shrink-0 text-primary ${
                        isCompact ? "text-[13px]" : "text-[16px]"
                      }`}
                    >
                      check
                    </span>
                  )}
                </button>
              );
            })}
          </div>,
          document.body
        )}
    </div>
  );
}
