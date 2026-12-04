/* TradingView-style charts for Kryllix Trade, built on TradingView Lightweight Charts™ (Apache-2.0).
   Chart times are shifted by the IST offset so the library's UTC axis shows Indian market time. */
(() => {
  const LWC = window.LightweightCharts;
  const IST_OFFSET = 19800;
  const MARKET_OPEN = 9 * 3600 + 15 * 60;
  const TIMEFRAMES = [1, 3, 5, 15];
  const price = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const compact = new Intl.NumberFormat("en-IN", { notation: "compact", maximumFractionDigits: 2 });
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);

  function toChartTime(value) {
    const ms = Date.parse(value);
    return Number.isFinite(ms) ? Math.floor(ms / 1000) + IST_OFFSET : null;
  }

  function palette() {
    return {
      background: css("--chart-bg"),
      text: css("--chart-text"),
      grid: css("--chart-grid"),
      border: css("--chart-border"),
      crosshair: css("--chart-crosshair"),
      up: css("--chart-up"),
      down: css("--chart-down"),
    };
  }

  function baseOptions(colors) {
    return {
      autoSize: true,
      layout: {
        background: { type: LWC.ColorType.Solid, color: colors.background },
        textColor: colors.text,
        fontFamily: '"Segoe UI", -apple-system, "Helvetica Neue", sans-serif',
        fontSize: 12,
      },
      grid: { vertLines: { color: colors.grid }, horzLines: { color: colors.grid } },
      rightPriceScale: { borderColor: colors.border },
      timeScale: { borderColor: colors.border, timeVisible: true, secondsVisible: false, rightOffset: 6, lockVisibleTimeRangeOnResize: true },
      crosshair: {
        mode: LWC.CrosshairMode.Normal,
        vertLine: { color: colors.crosshair, labelBackgroundColor: colors.crosshair },
        horzLine: { color: colors.crosshair, labelBackgroundColor: colors.crosshair },
      },
    };
  }

  function aggregate(candles, minutes) {
    if (minutes === 1) return candles;
    const size = minutes * 60;
    const buckets = new Map();
    for (const candle of candles) {
      const dayStart = Math.floor(candle.time / 86400) * 86400;
      const time = dayStart + MARKET_OPEN + Math.floor((candle.time - dayStart - MARKET_OPEN) / size) * size;
      const bucket = buckets.get(time);
      if (!bucket) {
        buckets.set(time, { ...candle, time });
      } else {
        bucket.high = Math.max(bucket.high, candle.high);
        bucket.low = Math.min(bucket.low, candle.low);
        bucket.close = candle.close;
        bucket.volume += candle.volume;
      }
    }
    return [...buckets.values()];
  }

  function normalizeCandles(candles) {
    const byTime = new Map();
    for (const candle of candles || []) {
      const time = toChartTime(candle.time);
      const open = Number(candle.open);
      const high = Number(candle.high);
      const low = Number(candle.low);
      const close = Number(candle.close);
      if (time === null || ![open, high, low, close].every(Number.isFinite)) continue;
      byTime.set(time, { time, open, high, low, close, volume: Number(candle.volume) || 0 });
    }
    return [...byTime.values()].sort((a, b) => a.time - b.time);
  }

  function snapTime(candles, target, minutes) {
    if (!Number.isFinite(target)) return null;
    const duration = minutes * 60;
    for (const candle of candles) {
      if (target >= candle.time && target < candle.time + duration) return candle.time;
    }
    return null;
  }

  function onThemeChange(callback) {
    new MutationObserver(callback).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
  }

  // Charts built inside a hidden tab have no width yet; fit them once they become visible.
  function fitWhenFirstVisible(host, chart) {
    let sized = host.clientWidth > 0;
    new ResizeObserver(() => {
      const nowSized = host.clientWidth > 0;
      if (nowSized && !sized) window.requestAnimationFrame(() => chart.timeScale().fitContent());
      sized = nowSized;
    }).observe(host);
  }

  class TradeChart {
    constructor(container) {
      this.container = container;
      this.timeframe = 1;
      this.showLevels = true;
      this.candles = [];
      this.trade = null;
      this.key = null;
      this.priceLines = [];
      this.title = "";
      container.classList.add("tc");
      container.innerHTML = `
        <div class="tc-toolbar">
          <div class="tc-group" data-role="timeframes">${TIMEFRAMES.map((minutes) =>
            `<button type="button" data-tf="${minutes}" title="${minutes} minute candles">${minutes}m</button>`).join("")}</div>
          <span class="tc-divider"></span>
          <button type="button" class="tc-toggle active" data-action="levels" title="Show entry, target and stop levels">Levels</button>
          <span class="tc-spacer"></span>
          <button type="button" data-action="fit" title="Fit all candles">⤢ Fit</button>
          <button type="button" data-action="shot" title="Save a PNG screenshot">⬇ PNG</button>
          <button type="button" data-action="full" title="Full screen">⛶</button>
        </div>
        <div class="tc-stage">
          <div class="tc-legend"></div>
          <div class="tc-canvas"></div>
          <div class="tc-overlay" hidden></div>
        </div>`;
      this.stage = container.querySelector(".tc-stage");
      this.legend = container.querySelector(".tc-legend");
      this.overlay = container.querySelector(".tc-overlay");
      const colors = palette();
      this.chart = LWC.createChart(container.querySelector(".tc-canvas"), baseOptions(colors));
      fitWhenFirstVisible(container, this.chart);
      this.series = this.chart.addSeries(LWC.CandlestickSeries, {
        upColor: colors.up, downColor: colors.down, borderVisible: false,
        wickUpColor: colors.up, wickDownColor: colors.down,
        priceFormat: { type: "price", precision: 2, minMove: 0.05 },
        autoscaleInfoProvider: (original) => this.autoscale(original()),
      });
      this.series.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });
      this.volume = this.chart.addSeries(LWC.HistogramSeries, {
        priceFormat: { type: "volume" }, priceScaleId: "volume", lastValueVisible: false, priceLineVisible: false,
      });
      this.chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      this.markers = LWC.createSeriesMarkers(this.series, []);
      this.chart.subscribeCrosshairMove((param) => this.updateLegend(param));
      container.addEventListener("click", (event) => this.handleClick(event));
      onThemeChange(() => this.applyTheme());
      this.syncToolbar();
      this.showMessage("Select a trade to load its chart.");
    }

    handleClick(event) {
      const button = event.target.closest("button");
      if (!button || !this.container.contains(button)) return;
      if (button.dataset.tf) {
        this.timeframe = Number(button.dataset.tf);
        this.syncToolbar();
        this.render({ keepRange: false });
      } else if (button.dataset.action === "levels") {
        this.showLevels = !this.showLevels;
        this.syncToolbar();
        this.drawLevels();
        this.refreshScale();
      } else if (button.dataset.action === "fit") {
        this.chart.timeScale().fitContent();
      } else if (button.dataset.action === "shot") {
        this.screenshot();
      } else if (button.dataset.action === "full") {
        if (document.fullscreenElement) document.exitFullscreen();
        else this.container.requestFullscreen?.();
      }
    }

    syncToolbar() {
      this.container.querySelectorAll("[data-tf]").forEach((button) =>
        button.classList.toggle("active", Number(button.dataset.tf) === this.timeframe));
      this.container.querySelector('[data-action="levels"]').classList.toggle("active", this.showLevels);
    }

    screenshot() {
      const canvas = this.chart.takeScreenshot();
      canvas.toBlob((blob) => {
        if (!blob) return;
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = `${(this.title || "chart").replace(/[^\w.-]+/g, "_")}.png`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      });
    }

    fit() {
      if (this.container.offsetParent !== null) this.chart.timeScale().fitContent();
    }

    applyTheme() {
      const colors = palette();
      this.chart.applyOptions(baseOptions(colors));
      this.series.applyOptions({
        upColor: colors.up, downColor: colors.down, wickUpColor: colors.up, wickDownColor: colors.down,
      });
      this.render({ keepRange: true });
    }

    showMessage(html, kind = "info") {
      if (!html) {
        this.overlay.hidden = true;
        return;
      }
      this.overlay.hidden = false;
      this.overlay.className = `tc-overlay ${kind}`;
      this.overlay.innerHTML = kind === "loading"
        ? `<span class="spinner"></span><span>${html}</span>` : `<span>${html}</span>`;
    }

    // Replaces chart contents. `key` identifies the trade so live refreshes keep the user's zoom/scroll.
    setTrade(candles, trade, { key, title, emptyMessage } = {}) {
      const sameTrade = key && key === this.key;
      this.key = key || null;
      this.trade = trade;
      this.title = title || "";
      this.candles = normalizeCandles(candles);
      if (!this.candles.length) {
        this.series.setData([]);
        this.volume.setData([]);
        this.markers.setMarkers([]);
        this.clearLevels();
        this.legend.innerHTML = `<strong>${esc(this.title)}</strong>`;
        this.showMessage(emptyMessage || "No 1-minute candles are available for this contract yet.", "empty");
        return;
      }
      this.showMessage(null);
      this.render({ keepRange: sameTrade });
    }

    render({ keepRange }) {
      if (!this.candles.length) return;
      const colors = palette();
      const range = keepRange ? this.chart.timeScale().getVisibleLogicalRange() : null;
      const previousCount = this.data?.length ?? 0;
      this.data = aggregate(this.candles, this.timeframe);
      this.byTime = new Map(this.data.map((bar) => [bar.time, bar]));
      this.series.setData(this.data.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));
      this.volume.setData(this.data.map((bar) => ({
        time: bar.time,
        value: bar.volume,
        color: (bar.close >= bar.open ? colors.up : colors.down) + "80",
      })));
      this.drawLevels();
      this.drawMarkers();
      if (!keepRange) this.refreshScale();
      if (range && previousCount) {
        const atEdge = range.to >= previousCount - 2;
        const shift = atEdge ? this.data.length - previousCount : 0;
        this.chart.timeScale().setVisibleLogicalRange({ from: range.from + shift, to: range.to + shift });
      } else {
        this.chart.timeScale().fitContent();
      }
      this.updateLegend();
    }

    levelValues() {
      if (!this.showLevels || !this.trade) return [];
      // TSL/MSL beyond the active stop would only squash the candles, so they are drawn but not autoscaled.
      return [this.trade.entry, this.trade.target, this.trade.stop, this.trade.mark_price]
        .filter((value) => value != null)
        .map(Number)
        .filter(Number.isFinite);
    }

    // Keeps entry, target and stop levels inside the visible price range.
    autoscale(info) {
      const levels = this.levelValues();
      if (!info || !levels.length) return info;
      return {
        ...info,
        priceRange: {
          minValue: Math.min(info.priceRange.minValue, ...levels),
          maxValue: Math.max(info.priceRange.maxValue, ...levels),
        },
      };
    }

    clearLevels() {
      for (const line of this.priceLines) this.series.removePriceLine(line);
      this.priceLines = [];
    }

    drawLevels() {
      this.clearLevels();
      if (!this.showLevels || !this.trade) return;
      const adjusted = Array.isArray(this.trade.stop_adjustments) && this.trade.stop_adjustments.length > 0;
      const levels = [
        ["LIVE MARK", this.trade.mark_price, "#00acc1"],
        ["ENTRY", this.trade.entry, "#2962ff"],
        ["TARGET", this.trade.target, "#089981"],
        ...(adjusted ? [["OLD STOP", this.trade.planned_stop, "#787b86"]] : []),
        [adjusted ? "NEW STOP LOSS" : "STOP LOSS", this.trade.stop, "#f23645"],
        ["MSL", this.trade.main_stop, "#ff9800"],
        ["TSL", this.trade.trailing_stop, "#9c27b0"],
      ];
      for (const [title, value, color] of levels) {
        const level = Number(value);
        if (value == null || !Number.isFinite(level)) continue;
        this.priceLines.push(this.series.createPriceLine({
          price: level, color, lineWidth: title === "NEW STOP LOSS" ? 2 : 1, lineStyle: LWC.LineStyle.Dashed,
          axisLabelVisible: true, title,
        }));
      }
    }

    refreshScale() {
      this.series.priceScale().applyOptions({ autoScale: true });
    }

    drawMarkers() {
      const markers = [];
      const trade = this.trade;
      const entries = Array.isArray(trade?.entries)
        ? trade.entries
        : trade?.entry_time
          ? [{
              sequence: 1, entry_time: trade.entry_time, entry_price: trade.entry_price,
              exit_time: trade.exit_time, exit_price: trade.exit_price,
              exit_reason: trade.exit_reason, pnl: trade.pnl, status: trade.exit_time ? "closed" : "open",
            }]
          : [];
      const many = entries.length > 1;
      for (const entry of entries) {
        const long = (entry.side || trade?.side) === "long";
        const entryTime = snapTime(this.data, toChartTime(entry.entry_time), this.timeframe);
        if (entryTime !== null) {
          markers.push({
            time: entryTime, position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown", color: "#2962ff",
            text: `${many ? `#${entry.sequence} ` : ""}${long ? "Buy" : "Sell"} ${entry.entry_price != null ? price.format(entry.entry_price) : ""}`.trim(),
          });
        }
        if (entry.status === "closed" && entry.exit_time) {
          const exitTime = snapTime(this.data, toChartTime(entry.exit_time), this.timeframe);
          if (exitTime !== null) {
            const profit = Number(entry.pnl) > 0;
            markers.push({
              time: exitTime, position: long ? "aboveBar" : "belowBar", shape: long ? "arrowDown" : "arrowUp", color: profit ? "#089981" : "#f23645",
              text: `${many ? `#${entry.sequence} ` : ""}${entry.exit_reason || "Exit"} ${entry.exit_price != null ? price.format(entry.exit_price) : ""}`.trim(),
            });
          }
        }
      }
      markers.sort((a, b) => a.time - b.time);
      this.markers.setMarkers(markers);
    }

    updateLegend(param) {
      if (!this.data?.length) return;
      const hovered = param?.time ? this.byTime.get(param.time) : null;
      const bar = hovered || this.data[this.data.length - 1];
      const previous = this.data[Math.max(0, this.data.indexOf(bar) - 1)];
      const change = bar.close - (previous === bar ? bar.open : previous.close);
      const percent = (previous === bar ? bar.open : previous.close)
        ? (change / (previous === bar ? bar.open : previous.close)) * 100 : 0;
      const tone = bar.close >= bar.open ? "up" : "down";
      const stamp = new Date((bar.time) * 1000).toISOString();
      this.legend.innerHTML = `
        <div class="tc-title"><strong>${esc(this.title)}</strong><span>· ${this.timeframe}m · ${stamp.slice(8, 10)}/${stamp.slice(5, 7)} ${stamp.slice(11, 16)} IST</span></div>
        <div class="tc-ohlc ${tone}">
          <span>O <b>${price.format(bar.open)}</b></span><span>H <b>${price.format(bar.high)}</b></span>
          <span>L <b>${price.format(bar.low)}</b></span><span>C <b>${price.format(bar.close)}</b></span>
          <span>${change >= 0 ? "+" : ""}${price.format(change)} (${change >= 0 ? "+" : ""}${percent.toFixed(2)}%)</span>
        </div>
        <div class="tc-volume">Volume <b>${compact.format(bar.volume)}</b></div>`;
    }
  }

  // Zero-based baseline area chart used for the equity curve and live P&L.
  class PnlChart {
    constructor(container) {
      this.container = container;
      container.classList.add("pc");
      container.innerHTML = '<div class="pc-canvas"></div><div class="tc-overlay" hidden></div>';
      this.overlay = container.querySelector(".tc-overlay");
      this.chart = LWC.createChart(container.querySelector(".pc-canvas"), baseOptions(palette()));
      fitWhenFirstVisible(container, this.chart);
      this.series = this.chart.addSeries(LWC.BaselineSeries, this.seriesOptions(palette()));
      this.points = [];
      onThemeChange(() => this.applyTheme());
      this.message("No data yet.");
    }

    seriesOptions(colors) {
      return {
        baseValue: { type: "price", price: 0 },
        topLineColor: colors.up, topFillColor1: colors.up + "55", topFillColor2: colors.up + "08",
        bottomLineColor: colors.down, bottomFillColor1: colors.down + "08", bottomFillColor2: colors.down + "55",
        lineWidth: 2,
        priceFormat: { type: "custom", minMove: 0.01, formatter: (value) => compact.format(value) },
      };
    }

    fit() {
      if (this.container.offsetParent !== null) this.chart.timeScale().fitContent();
    }

    applyTheme() {
      const colors = palette();
      this.chart.applyOptions(baseOptions(colors));
      this.series.applyOptions(this.seriesOptions(colors));
    }

    message(text) {
      this.overlay.hidden = !text;
      this.overlay.className = "tc-overlay empty";
      this.overlay.innerHTML = text ? `<span>${esc(text)}</span>` : "";
    }

    // points: [{ time: number | "YYYY-MM-DD", value }]
    setPoints(points, emptyText) {
      const seen = new Map();
      for (const point of points) {
        if (Number.isFinite(point.value) && point.time != null) seen.set(point.time, point);
      }
      const data = [...seen.values()].sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
      this.series.setData(data);
      this.message(data.length ? "" : emptyText || "No data yet.");
      if (data.length) this.chart.timeScale().fitContent();
    }
  }

  window.KryllixCharts = { TradeChart, PnlChart, toChartTime };
})();
