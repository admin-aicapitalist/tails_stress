import "@testing-library/jest-dom/vitest";

// jsdom implements neither ResizeObserver nor layout. Recharts needs both:
// ResponsiveContainer measures its parent, and tick placement measures label
// widths with a hidden <span>. A single fixed box for every element makes
// Recharts believe each tick label is as wide as the chart and drop all but
// one, so the text-measuring case gets an approximate width instead.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as never;

const CHAR_PX = 7;
const box = (width: number, height: number) => ({
  width, height, top: 0, left: 0, right: width, bottom: height, x: 0, y: 0, toJSON: () => ({}),
});

Object.defineProperty(HTMLElement.prototype, "getBoundingClientRect", {
  configurable: true,
  value(this: HTMLElement) {
    // Leaf text nodes are Recharts' measurement spans; size them by content.
    if (this.childElementCount === 0 && this.textContent) {
      return box(this.textContent.length * CHAR_PX, 16);
    }
    return box(800, 300);
  },
});
Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, value: 800 });
Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, value: 300 });
