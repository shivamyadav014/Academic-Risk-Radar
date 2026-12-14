(function () {
  const $ = (id) => document.getElementById(id);
  const root = document.querySelector(".asm");
  const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();
  const bandColor = (name) => css("--asm-" + name);
  const data = JSON.parse($("asm-chart-data").textContent);
  const palette = ["#7c3aed", "#0f766e", "#92400e", "#475569"];
  const formatScore = (value) => String(Number(value));

  const zones = {
    id: "assessment-zones",
    beforeDatasetsDraw(chart) {
      if (!chart.chartArea) return;
      const { ctx, chartArea, scales: { y } } = chart;
      data.zones.forEach((zone) => {
        ctx.save();
        ctx.globalAlpha = 0.08;
        ctx.fillStyle = bandColor(zone.band);
        ctx.fillRect(
          chartArea.left,
          y.getPixelForValue(zone.to),
          chartArea.right - chartArea.left,
          y.getPixelForValue(zone.from) - y.getPixelForValue(zone.to),
        );
        ctx.restore();
      });
    },
  };
  const targetLabel = {
    id: "assessment-target-label",
    afterDatasetsDraw(chart) {
      if (!chart.chartArea) return;
      const { ctx, chartArea, scales: { y } } = chart;
      ctx.save();
      ctx.fillStyle = css("--asm-accent");
      ctx.font = "600 11px sans-serif";
      ctx.textAlign = "right";
      ctx.textBaseline = "bottom";
      ctx.fillText(`${data.target}% target`, chartArea.right - 4, y.getPixelForValue(data.target) - 3);
      ctx.restore();
    },
  };

  if (window.Chart && data.labels.length) {
    const defaultLegendLabels = Chart.defaults.plugins.legend.labels.generateLabels;
    const datasets = data.datasets.map((dataset, index) => ({
      label: dataset.code,
      data: dataset.data,
      titles: dataset.titles,
      scores: dataset.scores,
      max_scores: dataset.max_scores,
      borderColor: palette[index % palette.length],
      borderWidth: 2,
      tension: 0,
      spanGaps: true,
      pointRadius: 5,
      pointBorderWidth: 1.5,
      pointBorderColor: css("--asm-card"),
      pointBackgroundColor: dataset.bands.map((name) => name ? bandColor(name) : "transparent"),
    }));
    datasets.push({
      label: `${data.target}% target`,
      data: data.labels.map(() => data.target),
      borderColor: css("--asm-accent"),
      borderDash: [6, 4],
      borderWidth: 1.5,
      pointRadius: 0,
      pointHoverRadius: 0,
    });

    const chart = new Chart($("asmChart"), {
      type: "line",
      plugins: [zones, targetLabel],
      data: { labels: data.labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          y: {
            min: data.y_ticks[0],
            max: data.y_ticks[data.y_ticks.length - 1],
            afterBuildTicks(axis) {
              axis.ticks = data.y_ticks.map((value) => ({ value }));
            },
            grid: { color: css("--asm-line") },
            ticks: { callback: (value) => String(value) },
          },
          x: {
            type: "time",
            time: {
              parser: "yyyy-MM-dd",
              unit: "day",
              displayFormats: { day: "MMM d" },
            },
            grid: { display: false },
            ticks: {
              autoSkip: true,
              maxTicksLimit: 8,
              minRotation: 0,
              maxRotation: 0,
            },
          },
        },
        plugins: {
          legend: {
            labels: {
              usePointStyle: true,
              pointStyle: "line",
              generateLabels(chart) {
                return defaultLegendLabels(chart).map((item) => {
                  const dataset = chart.data.datasets[item.datasetIndex];
                  return {
                    ...item,
                    fillStyle: dataset.borderColor,
                    strokeStyle: dataset.borderColor,
                    lineWidth: dataset.borderWidth,
                    lineDash: dataset.borderDash || [],
                    pointStyle: "line",
                  };
                });
              },
            },
          },
          tooltip: {
            callbacks: {
              label(context) {
                if (context.datasetIndex === data.datasets.length) {
                  return `${context.dataset.label}: ${context.parsed.y}%`;
                }
                const index = context.dataIndex;
                const dataset = context.dataset;
                return (
                  `${dataset.label} · ${dataset.titles[index]}: `
                  + `${formatScore(dataset.scores[index])} / ${formatScore(dataset.max_scores[index])}`
                );
              },
            },
          },
        },
      },
    });
    const courseKey = $("asmCourseKey");
    data.datasets.forEach((dataset, index) => {
      const item = document.createElement("span");
      const line = document.createElement("i");
      line.style.borderTopColor = palette[index % palette.length];
      item.append(line, document.createTextNode(dataset.code));
      courseKey.append(item);
    });
    const themeObserver = new MutationObserver(() => {
      chart.data.datasets.slice(0, data.datasets.length).forEach((dataset) => {
        dataset.pointBorderColor = css("--asm-card");
      });
      chart.data.datasets[data.datasets.length].borderColor = css("--asm-accent");
      chart.update("none");
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
  }

  const tbody = document.querySelector("#asmTable tbody");
  const rows = [...tbody.querySelectorAll("tr[data-course]")];
  let selectedCourse = "";

  function renderRows() {
    const query = $("asmQ").value.toLowerCase();
    const sort = $("asmSort").value;
    const comparators = {
      d: (left, right) => right.dataset.date.localeCompare(left.dataset.date),
      a: (left, right) => left.dataset.date.localeCompare(right.dataset.date),
      l: (left, right) => Number(left.dataset.pct) - Number(right.dataset.pct),
      h: (left, right) => Number(right.dataset.pct) - Number(left.dataset.pct),
    };
    let visibleCount = 0;
    rows.sort(comparators[sort]).forEach((row) => {
      const matches = (!selectedCourse || row.dataset.course === selectedCourse)
        && row.dataset.text.includes(query);
      row.hidden = !matches;
      if (matches) visibleCount += 1;
      tbody.appendChild(row);
    });
    $("asmCount").textContent = `· ${visibleCount}`;
  }

  document.querySelectorAll("#asmChips button").forEach((button) => {
    button.addEventListener("click", () => {
      selectedCourse = button.dataset.c;
      document.querySelectorAll("#asmChips button").forEach((chip) => {
        chip.classList.toggle("on", chip === button);
      });
      renderRows();
    });
  });
  $("asmQ").addEventListener("input", renderRows);
  $("asmSort").addEventListener("change", renderRows);
  renderRows();
})();
