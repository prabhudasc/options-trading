import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TradingDatePicker,
  buildMonthGrid,
  getLastTradingDayBefore,
  isWeekendIso,
} from "@/components/TradingDatePicker";

afterEach(() => {
  cleanup();
});

describe("TradingDatePicker", () => {
  it("opens an interactive calendar popover when clicked and selects a weekday date", () => {
    const onChange = vi.fn();
    render(
      <TradingDatePicker
        id="sim-date-picker"
        value="2026-11-25"
        maxDate="2026-11-28"
        onChange={onChange}
      />
    );

    const trigger = screen.getByRole("button", { name: "Select trading date" });
    expect(trigger).toHaveTextContent("2026-11-25");
    expect(screen.queryByRole("dialog", { name: "Trading date calendar" })).not.toBeInTheDocument();

    // Clicking trigger opens the calendar dialog showing November 2026
    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "Trading date calendar" });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent("November 2026");

    // Clicking a valid weekday (Tuesday 2026-11-24) invokes onChange and closes calendar
    const validDay = screen.getByRole("button", { name: "2026-11-24" });
    expect(validDay).not.toBeDisabled();
    fireEvent.click(validDay);

    expect(onChange).toHaveBeenCalledWith("2026-11-24");
    expect(screen.queryByRole("dialog", { name: "Trading date calendar" })).not.toBeInTheDocument();
  });

  it("disables weekend dates and future dates after maxDate", () => {
    const onChange = vi.fn();
    render(
      <TradingDatePicker
        value="2026-11-25"
        maxDate="2026-11-27"
        onChange={onChange}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "Select trading date" }));

    // 2026-11-21 is Saturday, 2026-11-22 is Sunday -> disabled
    const saturday = screen.getByRole("button", { name: "2026-11-21" });
    const sunday = screen.getByRole("button", { name: "2026-11-22" });
    expect(saturday).toBeDisabled();
    expect(sunday).toBeDisabled();

    // 2026-11-30 is Monday but > maxDate (2026-11-27) -> disabled
    const futureWeekday = screen.getByRole("button", { name: "2026-11-30" });
    expect(futureWeekday).toBeDisabled();

    fireEvent.click(saturday);
    fireEvent.click(futureWeekday);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("navigates to previous month and supports quick session presets and Escape dismissal", () => {
    const onChange = vi.fn();
    render(
      <TradingDatePicker
        value="2026-11-25"
        maxDate="2026-11-28"
        onChange={onChange}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "Select trading date" }));

    // Navigate back to October 2026 and pick a weekday (2026-10-15)
    fireEvent.click(screen.getByRole("button", { name: "Previous month" }));
    expect(screen.getByRole("dialog", { name: "Trading date calendar" })).toHaveTextContent(
      "October 2026"
    );

    // Next month button should be enabled now that we are in October (< November maxDate)
    expect(screen.getByRole("button", { name: "Next month" })).not.toBeDisabled();

    // Escape closes the calendar cleanly
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Trading date calendar" })).not.toBeInTheDocument();

    // Re-open and test "Last Session" preset (Saturday 2026-11-28 -> Friday 2026-11-27)
    fireEvent.click(screen.getByRole("button", { name: "Select trading date" }));
    fireEvent.click(screen.getByRole("button", { name: "Last Session" }));
    expect(onChange).toHaveBeenCalledWith("2026-11-27");
  });

  it("date helpers correctly classify weekends, build 42-cell month grids, and skip weekends", () => {
    expect(isWeekendIso("2026-11-28")).toBe(true); // Saturday
    expect(isWeekendIso("2026-11-29")).toBe(true); // Sunday
    expect(isWeekendIso("2026-11-27")).toBe(false); // Friday
    expect(getLastTradingDayBefore("2026-11-30")).toBe("2026-11-27"); // Monday -> Friday

    const grid = buildMonthGrid(2026, 10, "2026-11-28"); // November 2026
    expect(grid).toHaveLength(42);
    const nov27 = grid.find((c) => c.iso === "2026-11-27");
    const nov28 = grid.find((c) => c.iso === "2026-11-28");
    expect(nov27?.isDisabled).toBe(false);
    expect(nov28?.isDisabled).toBe(true);
  });
});
