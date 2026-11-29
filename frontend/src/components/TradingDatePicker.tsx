"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Calendar, ChevronDown, ChevronLeft, ChevronRight } from "lucide-react";

export interface TradingDatePickerProps {
  id?: string;
  value: string; // YYYY-MM-DD
  maxDate: string; // YYYY-MM-DD
  onChange: (nextDate: string) => void;
  disabled?: boolean;
}

const WEEKDAY_HEADERS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

export function formatIsoDate(year: number, monthIndex: number, day: number): string {
  const m = String(monthIndex + 1).padStart(2, "0");
  const d = String(day).padStart(2, "0");
  return `${year}-${m}-${d}`;
}

export function parseIsoDate(iso: string): { year: number; monthIndex: number; day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const monthIndex = Number(match[2]) - 1;
  const day = Number(match[3]);
  const probe = new Date(Date.UTC(year, monthIndex, day));
  if (
    probe.getUTCFullYear() !== year ||
    probe.getUTCMonth() !== monthIndex ||
    probe.getUTCDate() !== day
  ) {
    return null;
  }
  return { year, monthIndex, day };
}

export function isWeekendIso(iso: string): boolean {
  const parsed = parseIsoDate(iso);
  if (!parsed) return false;
  const dow = new Date(Date.UTC(parsed.year, parsed.monthIndex, parsed.day)).getUTCDay();
  return dow === 0 || dow === 6;
}

export function getLastTradingDayBefore(maxDateIso: string): string {
  const parsed = parseIsoDate(maxDateIso);
  const dt = parsed
    ? new Date(Date.UTC(parsed.year, parsed.monthIndex, parsed.day))
    : new Date();
  dt.setUTCDate(dt.getUTCDate() - 1);
  while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6) {
    dt.setUTCDate(dt.getUTCDate() - 1);
  }
  return formatIsoDate(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate());
}

export function shiftTradingDays(baseIso: string, daysBack: number): string {
  const parsed = parseIsoDate(baseIso);
  const dt = parsed
    ? new Date(Date.UTC(parsed.year, parsed.monthIndex, parsed.day))
    : new Date();
  dt.setUTCDate(dt.getUTCDate() - daysBack);
  while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6) {
    dt.setUTCDate(dt.getUTCDate() - 1);
  }
  return formatIsoDate(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate());
}

export interface CalendarCell {
  iso: string;
  day: number;
  inCurrentMonth: boolean;
  isWeekend: boolean;
  isFuture: boolean;
  isDisabled: boolean;
}

export function buildMonthGrid(year: number, monthIndex: number, maxDate: string): CalendarCell[] {
  const firstDow = new Date(Date.UTC(year, monthIndex, 1)).getUTCDay();
  const daysInMonth = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate();
  const daysInPrevMonth = new Date(Date.UTC(year, monthIndex, 0)).getUTCDate();

  const cells: CalendarCell[] = [];

  // Leading days from previous month
  const prevYear = monthIndex === 0 ? year - 1 : year;
  const prevMonth = monthIndex === 0 ? 11 : monthIndex - 1;
  for (let i = firstDow - 1; i >= 0; i--) {
    const day = daysInPrevMonth - i;
    const iso = formatIsoDate(prevYear, prevMonth, day);
    const isWeekend = isWeekendIso(iso);
    const isFuture = iso > maxDate;
    cells.push({
      iso,
      day,
      inCurrentMonth: false,
      isWeekend,
      isFuture,
      isDisabled: isWeekend || isFuture,
    });
  }

  // Current month days
  for (let day = 1; day <= daysInMonth; day++) {
    const iso = formatIsoDate(year, monthIndex, day);
    const isWeekend = isWeekendIso(iso);
    const isFuture = iso > maxDate;
    cells.push({
      iso,
      day,
      inCurrentMonth: true,
      isWeekend,
      isFuture,
      isDisabled: isWeekend || isFuture,
    });
  }

  // Trailing days to complete 42-cell (6-week) calendar grid
  const nextYear = monthIndex === 11 ? year + 1 : year;
  const nextMonth = monthIndex === 11 ? 0 : monthIndex + 1;
  let nextDay = 1;
  while (cells.length < 42) {
    const iso = formatIsoDate(nextYear, nextMonth, nextDay);
    const isWeekend = isWeekendIso(iso);
    const isFuture = iso > maxDate;
    cells.push({
      iso,
      day: nextDay,
      inCurrentMonth: false,
      isWeekend,
      isFuture,
      isDisabled: isWeekend || isFuture,
    });
    nextDay += 1;
  }

  return cells;
}

export function TradingDatePicker({
  id = "sim-date-picker",
  value,
  maxDate,
  onChange,
  disabled = false,
}: TradingDatePickerProps) {
  const parsedValue = parseIsoDate(value) ?? parseIsoDate(maxDate) ?? { year: 2026, monthIndex: 10, day: 27 };
  const [open, setOpen] = useState(false);
  const [viewYear, setViewYear] = useState(parsedValue.year);
  const [viewMonth, setViewMonth] = useState(parsedValue.monthIndex);
  const containerRef = useRef<HTMLDivElement | null>(null);

  // Sync displayed calendar month whenever value changes externally
  useEffect(() => {
    const parsed = parseIsoDate(value);
    if (parsed) {
      setViewYear(parsed.year);
      setViewMonth(parsed.monthIndex);
    }
  }, [value]);

  // Close popover on outside click or Escape key
  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
      }
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const cells = useMemo(
    () => buildMonthGrid(viewYear, viewMonth, maxDate),
    [viewYear, viewMonth, maxDate]
  );

  const maxParsed = parseIsoDate(maxDate);
  const canGoNextMonth =
    !maxParsed ||
    viewYear < maxParsed.year ||
    (viewYear === maxParsed.year && viewMonth < maxParsed.monthIndex);

  const handlePrevMonth = () => {
    if (viewMonth === 0) {
      setViewYear((y) => y - 1);
      setViewMonth(11);
    } else {
      setViewMonth((m) => m - 1);
    }
  };

  const handleNextMonth = () => {
    if (!canGoNextMonth) return;
    if (viewMonth === 11) {
      setViewYear((y) => y + 1);
      setViewMonth(0);
    } else {
      setViewMonth((m) => m + 1);
    }
  };

  const handleSelectDate = (iso: string) => {
    onChange(iso);
    setOpen(false);
  };

  return (
    <div ref={containerRef} className="relative">
      <button
        id={id}
        type="button"
        disabled={disabled}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label="Select trading date"
        onClick={() => setOpen((prev) => !prev)}
        className="font-mono-num inline-flex min-w-[156px] items-center justify-between gap-2 rounded-md border border-slate-800 bg-[#070b11] px-2.5 py-1.5 text-xs font-semibold text-slate-100 hover:border-sky-500/60 focus:border-sky-500 focus:outline-none disabled:opacity-50 transition-colors"
      >
        <span className="inline-flex items-center gap-2">
          <Calendar className="h-3.5 w-3.5 text-sky-400" />
          <span>{value}</span>
        </span>
        <ChevronDown
          className={`h-3.5 w-3.5 text-slate-400 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Trading date calendar"
          className="absolute left-0 top-full z-50 mt-1.5 w-[284px] rounded-lg border border-slate-700/90 bg-[#0c121d] p-3 shadow-2xl shadow-black/70"
        >
          {/* Month / Year Header */}
          <div className="mb-2.5 flex items-center justify-between">
            <button
              type="button"
              aria-label="Previous month"
              onClick={handlePrevMonth}
              className="rounded p-1 text-slate-300 hover:bg-slate-800 hover:text-white transition-colors"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <div className="text-xs font-bold tracking-wide text-slate-100">
              {MONTH_NAMES[viewMonth]} {viewYear}
            </div>
            <button
              type="button"
              aria-label="Next month"
              onClick={handleNextMonth}
              disabled={!canGoNextMonth}
              className="rounded p-1 text-slate-300 hover:bg-slate-800 hover:text-white disabled:opacity-30 transition-colors"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>

          {/* Weekday Labels */}
          <div className="mb-1 grid grid-cols-7 text-center font-mono-num text-[10px] font-bold uppercase text-slate-500">
            {WEEKDAY_HEADERS.map((wd) => (
              <div key={wd} className="py-1">
                {wd}
              </div>
            ))}
          </div>

          {/* Day Grid */}
          <div className="grid grid-cols-7 gap-0.5 font-mono-num text-xs">
            {cells.map((cell) => {
              const isSelected = cell.iso === value;
              return (
                <button
                  key={cell.iso}
                  type="button"
                  disabled={cell.isDisabled}
                  data-date={cell.iso}
                  aria-label={cell.iso}
                  aria-pressed={isSelected}
                  onClick={() => handleSelectDate(cell.iso)}
                  className={`h-8 w-full rounded text-center transition-colors ${
                    isSelected
                      ? "bg-sky-500 font-bold text-slate-950 shadow-sm"
                      : cell.isDisabled
                      ? "cursor-not-allowed text-slate-600/60"
                      : cell.inCurrentMonth
                      ? "text-slate-200 hover:bg-sky-500/20 hover:text-sky-200"
                      : "text-slate-500 hover:bg-slate-800 hover:text-slate-200"
                  }`}
                >
                  {cell.day}
                </button>
              );
            })}
          </div>

          {/* Quick Market Session Presets */}
          <div className="mt-2.5 flex items-center justify-between gap-1.5 border-t border-slate-800 pt-2.5">
            <button
              type="button"
              onClick={() => handleSelectDate(getLastTradingDayBefore(maxDate))}
              className="flex-1 rounded border border-slate-800 bg-[#070b11] px-2 py-1 text-[10px] font-semibold text-slate-300 hover:border-sky-500/50 hover:text-sky-300 transition-colors"
            >
              Last Session
            </button>
            <button
              type="button"
              onClick={() => handleSelectDate(shiftTradingDays(maxDate, 7))}
              className="flex-1 rounded border border-slate-800 bg-[#070b11] px-2 py-1 text-[10px] font-semibold text-slate-300 hover:border-sky-500/50 hover:text-sky-300 transition-colors"
            >
              1W Ago
            </button>
            <button
              type="button"
              onClick={() => handleSelectDate(shiftTradingDays(maxDate, 30))}
              className="flex-1 rounded border border-slate-800 bg-[#070b11] px-2 py-1 text-[10px] font-semibold text-slate-300 hover:border-sky-500/50 hover:text-sky-300 transition-colors"
            >
              1M Ago
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
