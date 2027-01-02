"use strict";

// Lecture des valeurs d'un graphique, au doigt ou à la souris.
function initChart(chart) {
  const svg = chart.querySelector("svg");
  const cross = chart.querySelector(".cross");
  const tip = chart.querySelector(".tip");
  const points = JSON.parse(chart.querySelector("script").textContent);
  const show = (event) => {
    const box = svg.getBoundingClientRect();
    const x = ((event.clientX - box.left) / box.width) * svg.viewBox.baseVal.width;
    const p = points.reduce((a, b) => (Math.abs(b[0] - x) < Math.abs(a[0] - x) ? b : a));
    cross.setAttribute("x1", p[0]);
    cross.setAttribute("x2", p[0]);
    cross.setAttribute("visibility", "visible");
    tip.replaceChildren(p[1]);
    for (const [name, text] of p[2]) {
      const value = document.createElement("strong");
      value.textContent = text;
      tip.append(" · ", `${name} `, value);
    }
  };
  svg.addEventListener("pointerdown", show);
  svg.addEventListener("pointermove", show);
}

function initCharts() {
  document.querySelectorAll(".chart").forEach(initChart);
}

// Actualisation sans perdre la position ni les tableaux ouverts.
async function refresh() {
  const main = document.querySelector("main[data-live]");
  if (!main || document.hidden) return;
  const offline = document.getElementById("offline");
  try {
    const response = await fetch(location.pathname + location.search, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error(response.status);
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const fresh = page.querySelector("main");
    for (const open of main.querySelectorAll("details[open]")) {
      const same = fresh.querySelector(`#${open.id}`);
      if (same) same.open = true;
    }
    main.replaceWith(fresh);
    offline.hidden = true;
    initCharts();
  } catch {
    offline.hidden = false;
  }
}

initCharts();
setInterval(refresh, 60000);
document.addEventListener("visibilitychange", refresh);
