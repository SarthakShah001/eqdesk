// eqdesk: charts, sortable tables, search and screener filters. No outside code.
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function inrGroup(x, dp) {
    var neg = x < 0; x = Math.abs(x);
    var s = x.toFixed(dp), parts = s.split("."), i = parts[0];
    if (i.length > 3) {
      var last = i.slice(-3), rest = i.slice(0, -3);
      rest = rest.replace(/\B(?=(\d{2})+(?!\d))/g, ",");
      i = rest + "," + last;
    }
    return (neg ? "-" : "") + i + (parts[1] ? "." + parts[1] : "");
  }
  function fmt(v, kind) {
    if (v === null || v === undefined || isNaN(v)) return "n/a";
    if (kind === "pct") return (v > 0 ? "+" : "") + v.toFixed(1) + "%";
    if (kind === "pctabs") return v.toFixed(1) + "%";
    if (kind === "inr") return "₹" + inrGroup(v, Math.abs(v) >= 1000 ? 0 : 2);
    if (kind === "cr") return "₹" + inrGroup(v, Math.abs(v) >= 100 ? 0 : 1) + " cr";
    if (kind === "x") return v.toFixed(1) + "x";
    if (kind === "idx") return v.toFixed(1);
    return inrGroup(v, Math.abs(v) >= 1000 ? 0 : 2);
  }
  function niceTicks(lo, hi, n) {
    if (hi === lo) { hi = lo + 1; lo = lo - 1; }
    var span = hi - lo, step = Math.pow(10, Math.floor(Math.log10(span / n))), err = n / span * step;
    if (err <= 0.15) step *= 10; else if (err <= 0.35) step *= 5; else if (err <= 0.75) step *= 2;
    var out = [], v = Math.ceil(lo / step) * step;
    for (; v <= hi + step * 1e-9; v += step) out.push(+v.toFixed(10));
    return out;
  }
  var MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  function dlabel(s, span) {
    var y = s.slice(2, 4), m = MON[+s.slice(5, 7) - 1], d = +s.slice(8, 10);
    return span > 400 ? m + " " + y : span > 60 ? m + " " + y : d + " " + m;
  }
  function dfull(s) { return +s.slice(8, 10) + " " + MON[+s.slice(5, 7) - 1] + " " + s.slice(0, 4); }
  function days(a, b) { return (Date.parse(b) - Date.parse(a)) / 864e5; }

  // ------------------------------------------------------------- line chart
  function lineChart(box, spec) {
    var ranges = spec.ranges || null, cur = spec.range || "1Y", rebase = !!spec.rebase;
    var ctl = box.querySelector(".ctl-ranges"), cmp = box.querySelector(".ctl-compare");
    var area = box.querySelector(".chart");
    var tip = document.createElement("div"); tip.className = "tip"; area.appendChild(tip);
    function cut(points, r) {
      if (!r || r === "MAX" || !points.length) return points;
      var n = { "1M": 31, "3M": 92, "6M": 183, "1Y": 366, "3Y": 1096, "5Y": 1827 }[r] || 366;
      var end = points[points.length - 1][0], startMs = Date.parse(end) - n * 864e5;
      return points.filter(function (p) { return Date.parse(p[0]) >= startMs; });
    }
    function draw() {
      area.querySelectorAll("svg").forEach(function (s) { s.remove(); });
      var W = Math.max(area.clientWidth, 280), H = spec.height || 260, L = 56, R = 14, T = 10, B = 26;
      var series = spec.series.map(function (s) {
        var pts = cut(s.points, ranges ? cur : null);
        if (rebase && pts.length) { var b0 = pts[0][1]; pts = pts.map(function (p) { return [p[0], p[1] / b0 * 100]; }); }
        return { name: s.name, color: s.color, pts: pts, dash: s.dash, compare: s.compare };
      }).filter(function (s) { return s.pts.length > 1 && (!s.compare || rebase); });
      if (!series.length) { area.innerHTML = '<div class="empty">Not enough data to chart.</div>'; return; }
      var all = [], dates = {};
      series.forEach(function (s) { s.pts.forEach(function (p) { all.push(p[1]); dates[p[0]] = 1; }); });
      var dl = Object.keys(dates).sort(), d0 = dl[0], d1 = dl[dl.length - 1], span = Math.max(days(d0, d1), 1);
      var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), pad = (hi - lo) * 0.06 || 1;
      if (spec.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
      var ticks = niceTicks(lo - pad, hi + pad, 5); lo = Math.min(lo - pad, ticks[0]); hi = Math.max(hi + pad, ticks[ticks.length - 1]);
      var x = function (d) { return L + (W - L - R) * days(d0, d) / span; };
      var y = function (v) { return T + (H - T - B) * (1 - (v - lo) / (hi - lo)); };
      var svg = el("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img", "aria-label": spec.title || "chart" }, null);
      ticks.forEach(function (t) {
        el("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), "class": t === 0 && spec.zero ? "zero" : "gridl" }, svg);
        var tx = el("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end", "class": "axis" }, svg);
        tx.textContent = fmt(t, rebase ? "idx" : (spec.axisFmt || spec.fmt));
      });
      var nx = Math.max(2, Math.floor((W - L - R) / 90)), seen = {};
      for (var i = 0; i <= nx; i++) {
        var idx = Math.round(i * (dl.length - 1) / nx), d = dl[idx], lab = dlabel(d, span);
        if (seen[lab]) continue; seen[lab] = 1;
        var t2 = el("text", { x: x(d), y: H - 6, "text-anchor": i === 0 ? "start" : i === nx ? "end" : "middle", "class": "axis" }, svg);
        t2.textContent = lab;
      }
      series.forEach(function (s) {
        var dstr = s.pts.map(function (p, i) { return (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(p[1]).toFixed(1); }).join("");
        var a = { d: dstr, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round" };
        if (s.dash) a["stroke-dasharray"] = "5 4";
        el("path", a, svg);
      });
      var cross = el("line", { y1: T, y2: H - B, stroke: "#8a9099", "stroke-width": 1, visibility: "hidden" }, svg);
      var dots = series.map(function (s) { return el("circle", { r: 4, fill: s.color, stroke: "#fff", "stroke-width": 2, visibility: "hidden" }, svg); });
      var hit = el("rect", { x: L, y: T, width: W - L - R, height: H - T - B, fill: "transparent" }, svg);
      function move(ev) {
        var r = svg.getBoundingClientRect(), px = (ev.clientX - r.left) * W / r.width;
        var target = Date.parse(d0) + (px - L) / (W - L - R) * span * 864e5, html = "", any = false, xs = 0;
        series.forEach(function (s, k) {
          var best = null, bd = 1e18;
          for (var j = 0; j < s.pts.length; j++) { var dd = Math.abs(Date.parse(s.pts[j][0]) - target); if (dd < bd) { bd = dd; best = s.pts[j]; } }
          if (!best) return;
          any = true; xs = x(best[0]);
          dots[k].setAttribute("cx", x(best[0])); dots[k].setAttribute("cy", y(best[1])); dots[k].setAttribute("visibility", "visible");
          if (!html) html = "<b>" + dfull(best[0]) + "</b>";
          html += '<div><i style="background:' + s.color + '"></i>' + s.name + ": " + fmt(best[1], rebase ? "idx" : spec.fmt) + "</div>";
        });
        if (!any) return;
        cross.setAttribute("x1", xs); cross.setAttribute("x2", xs); cross.setAttribute("visibility", "visible");
        tip.innerHTML = html; tip.style.display = "block";
        var left = xs * r.width / W + 12; if (left + tip.offsetWidth > r.width) left = xs * r.width / W - tip.offsetWidth - 12;
        tip.style.left = left + "px"; tip.style.top = "8px";
      }
      hit.addEventListener("mousemove", move);
      hit.addEventListener("mouseleave", function () {
        tip.style.display = "none"; cross.setAttribute("visibility", "hidden");
        dots.forEach(function (d) { d.setAttribute("visibility", "hidden"); });
      });
      area.insertBefore(svg, tip);
    }
    if (ctl) ctl.addEventListener("click", function (ev) {
      var b = ev.target.closest("button"); if (!b) return;
      cur = b.getAttribute("data-r");
      ctl.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
      draw();
    });
    if (cmp) cmp.addEventListener("change", function () { rebase = cmp.checked; draw(); });
    draw();
    var t; window.addEventListener("resize", function () { clearTimeout(t); t = setTimeout(draw, 120); });
  }

  // ------------------------------------------------------------- bar chart (one series, signed)
  function barChart(box, spec) {
    var area = box.querySelector(".chart");
    var tip = document.createElement("div"); tip.className = "tip"; area.appendChild(tip);
    function draw() {
      area.querySelectorAll("svg").forEach(function (s) { s.remove(); });
      var W = Math.max(area.clientWidth, 260), H = spec.height || 200, L = 56, R = 8, T = 10, B = 24;
      var v = spec.values, n = v.length; if (!n) return;
      var lo = Math.min(0, Math.min.apply(null, v.filter(function (a) { return a !== null; })));
      var hi = Math.max(0, Math.max.apply(null, v.filter(function (a) { return a !== null; })));
      var ticks = niceTicks(lo, hi, 4); lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
      var y = function (a) { return T + (H - T - B) * (1 - (a - lo) / (hi - lo || 1)); };
      var bw = (W - L - R) / n, gap = Math.max(2, bw * 0.28);
      var svg = el("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img", "aria-label": spec.title || "bars" }, null);
      ticks.forEach(function (t) {
        el("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), "class": t === 0 ? "zero" : "gridl" }, svg);
        var tx = el("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end", "class": "axis" }, svg); tx.textContent = fmt(t, spec.axisFmt || spec.fmt);
      });
      var every = Math.ceil(n / Math.max(1, Math.floor((W - L - R) / 52)));
      v.forEach(function (a, i) {
        var x0 = L + i * bw + gap / 2, w = bw - gap;
        if (i % every === 0 || i === n - 1) {
          var tl = el("text", { x: x0 + w / 2, y: H - 6, "text-anchor": "middle", "class": "axis" }, svg); tl.textContent = spec.labels[i];
        }
        if (a === null) return;
        var y0 = y(Math.max(a, 0)), h = Math.max(1, Math.abs(y(a) - y(0)));
        var col = spec.signed ? (a >= 0 ? "#1a7f37" : "#cf222e") : (spec.color || "#257de0");
        var r = Math.min(4, w / 2, h / 2);
        var path = a >= 0
          ? "M" + x0 + "," + (y0 + h) + "V" + (y0 + r) + "Q" + x0 + "," + y0 + " " + (x0 + r) + "," + y0 + "H" + (x0 + w - r) + "Q" + (x0 + w) + "," + y0 + " " + (x0 + w) + "," + (y0 + r) + "V" + (y0 + h) + "Z"
          : "M" + x0 + "," + y(0) + "V" + (y(a) - r) + "Q" + x0 + "," + y(a) + " " + (x0 + r) + "," + y(a) + "H" + (x0 + w - r) + "Q" + (x0 + w) + "," + y(a) + " " + (x0 + w) + "," + (y(a) - r) + "V" + y(0) + "Z";
        var bar = el("path", { d: path, fill: col }, svg);
        var hit = el("rect", { x: L + i * bw, y: T, width: bw, height: H - T - B, fill: "transparent" }, svg);
        hit.addEventListener("mousemove", function () {
          bar.setAttribute("opacity", ".8");
          tip.innerHTML = "<b>" + (spec.tipLabels ? spec.tipLabels[i] : spec.labels[i]) + "</b>" + spec.name + ": " + fmt(a, spec.fmt)
            + (spec.extra && spec.extra[i] ? "<div>" + spec.extra[i] + "</div>" : "");
          tip.style.display = "block";
          var rr = svg.getBoundingClientRect(), left = (x0 + w + 8) * rr.width / W;
          if (left + tip.offsetWidth > rr.width) left = x0 * rr.width / W - tip.offsetWidth - 8;
          tip.style.left = left + "px"; tip.style.top = "6px";
        });
        hit.addEventListener("mouseleave", function () { bar.removeAttribute("opacity"); tip.style.display = "none"; });
      });
      area.insertBefore(svg, tip);
    }
    draw();
    var t; window.addEventListener("resize", function () { clearTimeout(t); t = setTimeout(draw, 120); });
  }

  // ------------------------------------------------------------- sparkline
  function spark(svg) {
    var v = JSON.parse(svg.getAttribute("data-v") || "[]"); if (v.length < 2) return;
    var W = 200, H = 36, lo = Math.min.apply(null, v), hi = Math.max.apply(null, v), rng = hi - lo || 1;
    var d = v.map(function (a, i) { return (i ? "L" : "M") + (i * W / (v.length - 1)).toFixed(1) + "," + (H - 3 - (a - lo) / rng * (H - 6)).toFixed(1); }).join("");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H); svg.setAttribute("preserveAspectRatio", "none");
    el("path", { d: d, fill: "none", stroke: v[v.length - 1] >= v[0] ? "#1a7f37" : "#cf222e", "stroke-width": 1.6, "vector-effect": "non-scaling-stroke" }, svg);
  }

  // ------------------------------------------------------------- sortable tables
  function sortable(table) {
    var ths = table.querySelectorAll("th[data-sort]");
    ths.forEach(function (th, ci) {
      th.addEventListener("click", function () {
        var idx = Array.prototype.indexOf.call(th.parentNode.children, th);
        var asc = !th.classList.contains("desc") && th.classList.contains("asc") ? false : !th.classList.contains("asc");
        if (!th.classList.contains("asc") && !th.classList.contains("desc")) asc = th.getAttribute("data-sort") === "text";
        ths.forEach(function (x) { x.classList.remove("asc", "desc"); });
        th.classList.add(asc ? "asc" : "desc");
        var body = table.tBodies[0], rows = Array.prototype.slice.call(body.rows);
        var num = th.getAttribute("data-sort") !== "text";
        rows.sort(function (a, b) {
          var A = a.cells[idx], Bc = b.cells[idx];
          var va = A.getAttribute("data-v"), vb = Bc.getAttribute("data-v");
          if (va === null) va = A.textContent.trim(); if (vb === null) vb = Bc.textContent.trim();
          if (num) {
            va = va === "" ? null : +va; vb = vb === "" ? null : +vb;
            if (va === null && vb === null) return 0; if (va === null) return 1; if (vb === null) return -1;
            return asc ? va - vb : vb - va;
          }
          return asc ? va.localeCompare(vb) : vb.localeCompare(va);
        });
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
  }

  // ------------------------------------------------------------- screener filters
  function screener(form) {
    var table = document.getElementById(form.getAttribute("data-table"));
    var count = document.getElementById("scr-count");
    var GR = { "A+": 12, "A": 11, "A-": 10, "B+": 9, "B": 8, "B-": 7, "C+": 6, "C": 5, "C-": 4, "D+": 3, "D": 2, "F": 1 };
    function apply() {
      var q = (form.q.value || "").toLowerCase(), sec = form.sector.value, mine = form.mine.checked;
      var mins = {}; form.querySelectorAll("select[data-min]").forEach(function (s) { if (s.value) mins[s.getAttribute("data-min")] = GR[s.value]; });
      var nums = {}; form.querySelectorAll("input[data-num]").forEach(function (i) { if (i.value !== "") nums[i.getAttribute("data-num")] = { v: +i.value, op: i.getAttribute("data-op") }; });
      var shown = 0;
      Array.prototype.forEach.call(table.tBodies[0].rows, function (r) {
        var ok = true;
        if (q && r.getAttribute("data-q").indexOf(q) < 0) ok = false;
        if (ok && sec && r.getAttribute("data-sector") !== sec) ok = false;
        if (ok && mine && r.getAttribute("data-mine") !== "1") ok = false;
        for (var f in mins) { var g = GR[r.getAttribute("data-g-" + f)] || 0; if (g < mins[f]) { ok = false; break; } }
        for (var k in nums) {
          var raw = r.getAttribute("data-n-" + k); if (raw === null || raw === "") { ok = false; break; }
          var x = +raw; if ((nums[k].op === "min" && x < nums[k].v) || (nums[k].op === "max" && x > nums[k].v)) { ok = false; break; }
        }
        r.style.display = ok ? "" : "none"; if (ok) shown++;
      });
      if (count) count.textContent = shown;
    }
    form.addEventListener("input", apply); form.addEventListener("change", apply);
    form.addEventListener("submit", function (e) { e.preventDefault(); });
    document.querySelectorAll("[data-preset]").forEach(function (b) {
      b.addEventListener("click", function () {
        form.reset();
        var p = JSON.parse(b.getAttribute("data-preset"));
        for (var k in p) { var f = form.querySelector('[name="' + k + '"]'); if (f) { if (f.type === "checkbox") f.checked = !!p[k]; else f.value = p[k]; } }
        apply();
        var sortBy = b.getAttribute("data-sortby");
        if (sortBy) { var th = table.querySelector('th[data-key="' + sortBy + '"]'); if (th) { th.classList.remove("asc", "desc"); th.click(); if (th.classList.contains("asc")) th.click(); } }
      });
    });
    apply();
  }

  // ------------------------------------------------------------- search
  function search(box) {
    var input = box.querySelector("input"), dd = box.querySelector(".dd"), timer, sel = -1, items = [];
    function render(list) {
      items = list; sel = -1;
      dd.innerHTML = "";
      list.forEach(function (it) {
        var a = document.createElement("a"); a.href = "/stocks/" + encodeURIComponent(it.symbol);
        var b = document.createElement("b"); b.textContent = it.symbol; a.appendChild(b);
        var s = document.createElement("small"); s.textContent = it.name || ""; a.appendChild(s);
        dd.appendChild(a);
      });
      dd.style.display = list.length ? "block" : "none";
    }
    input.addEventListener("input", function () {
      clearTimeout(timer);
      var q = input.value.trim(); if (!q) { render([]); return; }
      timer = setTimeout(function () {
        fetch("/api/search?q=" + encodeURIComponent(q)).then(function (r) { return r.json(); }).then(render).catch(function () {});
      }, 120);
    });
    input.addEventListener("keydown", function (e) {
      var links = dd.querySelectorAll("a");
      if (e.key === "ArrowDown") { sel = Math.min(sel + 1, links.length - 1); e.preventDefault(); }
      else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); e.preventDefault(); }
      else if (e.key === "Enter" && sel >= 0 && links[sel]) { e.preventDefault(); location.href = links[sel].href; return; }
      else if (e.key === "Escape") { render([]); return; }
      links.forEach(function (a, i) { a.classList.toggle("sel", i === sel); });
    });
    document.addEventListener("click", function (e) { if (!box.contains(e.target)) dd.style.display = "none"; });
    document.addEventListener("keydown", function (e) {
      if (e.key === "/" && document.activeElement.tagName !== "INPUT") { e.preventDefault(); input.focus(); }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-chart]").forEach(function (box) {
      var src = document.getElementById(box.getAttribute("data-chart")); if (!src) return;
      var spec = JSON.parse(src.textContent);
      (spec.type === "bar" ? barChart : lineChart)(box, spec);
    });
    document.querySelectorAll("svg.spark").forEach(spark);
    document.querySelectorAll("table.sortable").forEach(sortable);
    document.querySelectorAll("form.screener").forEach(screener);
    document.querySelectorAll(".search").forEach(search);
  });
})();
