(function () {
    const tableBody = document.querySelector('[data-attendance-history]');
    const cards = Array.from(document.querySelectorAll('[data-attendance-course]'));
    if (tableBody) {
        const rows = Array.from(tableBody.querySelectorAll('[data-attendance-row]'));
        const search = document.querySelector('[data-attendance-search]');
        const sort = document.querySelector('[data-attendance-sort]');
        const count = document.querySelector('[data-attendance-count]');
        const noResults = tableBody.querySelector('[data-attendance-no-results]');
        let activeCourse = null;

        if (search && sort && count && rows.length) {
            const sorters = {
                newest: (left, right) => right.dataset.date.localeCompare(left.dataset.date),
                oldest: (left, right) => left.dataset.date.localeCompare(right.dataset.date),
                lowest: (left, right) => Number(left.dataset.pct || 0) - Number(right.dataset.pct || 0),
                highest: (left, right) => Number(right.dataset.pct || 0) - Number(left.dataset.pct || 0),
            };

            const renderRows = () => {
                const query = search.value.trim().toLowerCase();
                const visibleRows = rows.filter((row) =>
                    `${row.dataset.course} ${row.dataset.name}`.includes(query)
                    && (!activeCourse || row.dataset.course === activeCourse)
                );
                visibleRows.sort(sorters[sort.value] || sorters.newest);
                rows.forEach((row) => {
                    row.hidden = !visibleRows.includes(row);
                });
                visibleRows.forEach((row) => tableBody.appendChild(row));
                if (noResults) {
                    tableBody.appendChild(noResults);
                }
                count.textContent = String(visibleRows.length);
                if (noResults) {
                    noResults.hidden = visibleRows.length > 0;
                }
            };

            search.addEventListener('input', renderRows);
            sort.addEventListener('change', renderRows);
            renderRows();

            const toggleCourse = (card) => {
                const course = card.dataset.attendanceCourse;
                activeCourse = activeCourse === course ? null : course;
                cards.forEach((item) => {
                    const selected = item.dataset.attendanceCourse === activeCourse;
                    item.classList.toggle('is-selected', selected);
                    item.setAttribute('aria-pressed', String(selected));
                });
                renderRows();
            };

            cards.forEach((card) => {
                card.addEventListener('click', () => toggleCourse(card));
                card.addEventListener('keydown', (event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        toggleCourse(card);
                    }
                });
            });
        }
    }

    const canvas = document.querySelector('[data-student-attendance-chart]');
    const chartDataElement = document.getElementById('student-attendance-chart-data');
    if (!canvas || !chartDataElement) {
        return;
    }

    const fallback = document.querySelector('[data-attendance-chart-fallback]');
    if (!window.Chart) {
        canvas.hidden = true;
        if (fallback) {
            fallback.hidden = false;
        }
        return;
    }

    const chartData = JSON.parse(chartDataElement.textContent);
    if (!chartData.labels.length) {
        canvas.hidden = true;
        if (fallback) {
            fallback.hidden = false;
        }
        return;
    }

    const styles = getComputedStyle(canvas);
    const bandColors = {
        ok: styles.getPropertyValue('--attendance-ok').trim(),
        mid: styles.getPropertyValue('--attendance-mid').trim(),
        warn: styles.getPropertyValue('--attendance-warn').trim(),
        low: styles.getPropertyValue('--attendance-low').trim(),
    };
    const PALETTE = ['#7c3aed', '#0f766e', '#92400e', '#475569'];
    const cardColor = styles.getPropertyValue('--color-surface').trim() || '#fff';
    const accentColor = styles.getPropertyValue('--color-primary').trim() || '#b5471d';
    const datasets = chartData.datasets.map((dataset, index) => {
        const lineColor = PALETTE[index % PALETTE.length];
        return {
            label: dataset.label,
            data: dataset.data,
            borderColor: lineColor,
            backgroundColor: lineColor,
            borderWidth: 2,
            pointRadius: 5,
            pointHoverRadius: 6,
            pointBackgroundColor: dataset.bands.map((band) => bandColors[band] || lineColor),
            pointBorderColor: cardColor,
            pointBorderWidth: 1.5,
            pointHoverBackgroundColor: dataset.bands.map((band) => bandColors[band] || lineColor),
            tension: 0,
            spanGaps: true,
        };
    });
    datasets.push({
        label: chartData.target_label,
        data: chartData.labels.map(() => chartData.target),
        borderColor: accentColor,
        borderDash: [6, 5],
        borderWidth: 1.5,
        pointRadius: 0,
        pointHoverRadius: 0,
    });

    const bandZonePlugin = {
        id: 'attendanceBandZones',
        beforeDatasetsDraw(chart) {
            const { ctx, chartArea } = chart;
            if (!chartArea) {
                return;
            }

            const y = chart.scales.y;
            ctx.save();
            chartData.band_ranges.forEach((range) => {
                const top = y.getPixelForValue(range.max);
                const bottom = y.getPixelForValue(range.min);
                ctx.fillStyle = bandColors[range.band];
                ctx.globalAlpha = 0.08;
                ctx.fillRect(chartArea.left, top, chartArea.right - chartArea.left, bottom - top);
            });
            ctx.restore();
        },
    };
    const targetLabelPlugin = {
        id: 'attendanceTargetLabel',
        afterDatasetsDraw(chart) {
            const { ctx, chartArea } = chart;
            if (!chartArea) {
                return;
            }

            ctx.save();
            ctx.fillStyle = accentColor;
            ctx.font = `${window.Chart.defaults.font.weight} ${window.Chart.defaults.font.size}px ${window.Chart.defaults.font.family}`;
            ctx.textAlign = 'right';
            ctx.textBaseline = 'bottom';
            ctx.fillText(
                chartData.target_label,
                chartArea.right - 4,
                chart.scales.y.getPixelForValue(chartData.target) - 4,
            );
            ctx.restore();
        },
    };

    new window.Chart(canvas, {
        type: 'line',
        data: {
            labels: chartData.labels.map((label) => new Date(`${label}T00:00:00`).toLocaleDateString(
                undefined,
                { month: 'short', day: 'numeric' },
            )),
            datasets,
        },
        plugins: [bandZonePlugin, targetLabelPlugin],
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                x: {
                    ticks: {
                        color: styles.getPropertyValue('--color-text-muted').trim(),
                        autoSkip: true,
                        autoSkipPadding: 40,
                        maxRotation: 0,
                        minRotation: 0,
                    },
                    grid: { color: styles.getPropertyValue('--color-border').trim() },
                },
                y: {
                    min: chartData.percent_min,
                    max: chartData.percent_max,
                    ticks: {
                        color: styles.getPropertyValue('--color-text-muted').trim(),
                        callback: (value) => `${value}%`,
                    },
                    grid: { color: styles.getPropertyValue('--color-border').trim() },
                },
            },
            plugins: {
                legend: {
                    display: true,
                    labels: { color: styles.getPropertyValue('--color-text').trim() },
                },
                tooltip: {
                    callbacks: {
                        label: (context) => `${context.dataset.label}: ${context.parsed.y}%`,
                    },
                },
            },
        },
    });
})();
