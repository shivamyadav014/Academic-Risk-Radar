(() => {
    'use strict';

    const configNode = document.getElementById('my-progress-data');
    const dialog = document.querySelector('[data-progress-dialog]');
    const dialogBody = document.querySelector('[data-dialog-body]');
    const toast = document.querySelector('[data-progress-toast]');
    if (!configNode || !dialog || !dialogBody || !toast) return;

    const chartData = JSON.parse(configNode.textContent || '{}');
    const chartAlternative = document.querySelector('.my-progress-chart-alt');
    if (chartAlternative && chartData.alternative) {
        chartAlternative.textContent = chartData.alternative;
    }
    let toastTimer;
    let previousFocus = null;

    function showToast(message) {
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => { toast.hidden = true; }, 3500);
    }

    function appendText(parent, label, value) {
        if (value === null || value === undefined || value === '') return;
        const paragraph = document.createElement('p');
        const strong = document.createElement('strong');
        strong.textContent = `${label}: `;
        paragraph.append(strong, document.createTextNode(String(value)));
        parent.appendChild(paragraph);
    }

    function renderSnapshot(data) {
        appendText(dialogBody, 'Recorded', data.date);
        appendText(dialogBody, 'Indicator score', Number(data.score).toFixed(1));
        appendText(dialogBody, 'Stored support signal', data.band_label);
        appendText(dialogBody, 'Indicator model version', data.model_version);

        if (!Array.isArray(data.factors) || data.factors.length === 0) return;
        const heading = document.createElement('h3');
        heading.textContent = 'Stored contributing factors';
        dialogBody.appendChild(heading);
        const list = document.createElement('ul');
        data.factors.forEach((factor) => {
            const item = document.createElement('li');
            const points = factor.points === null || factor.points === undefined
                ? '' : ` · ${factor.points} points`;
            item.textContent = `${factor.name}${points}`;
            list.appendChild(item);
        });
        dialogBody.appendChild(list);
    }

    function renderIntervention(data) {
        appendText(dialogBody, 'Activity', data.type);
        appendText(dialogBody, 'Recorded', data.date);
        appendText(dialogBody, 'Status', data.status);
        appendText(dialogBody, 'Mentor', data.mentor);
        const details = data.details || {};
        appendText(dialogBody, 'Summary', details.summary);
        appendText(dialogBody, 'Identified issue', details.identified_issue);
        appendText(dialogBody, 'Agreed action', details.action_agreed);
        appendText(dialogBody, 'Outcome', details.outcome);
    }

    async function openDetail(url, kind, trigger) {
        previousFocus = trigger || document.activeElement;
        dialogBody.replaceChildren();
        const loading = document.createElement('p');
        loading.textContent = 'Loading record details…';
        dialogBody.appendChild(loading);
        dialog.showModal();
        try {
            const response = await fetch(url, {
                method: 'GET',
                credentials: 'same-origin',
                headers: { Accept: 'application/json' }
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Unable to load record details.');
            dialogBody.replaceChildren();
            if (kind === 'snapshot') renderSnapshot(data);
            else renderIntervention(data);
        } catch (error) {
            dialogBody.replaceChildren();
            const message = document.createElement('p');
            message.textContent = 'Record details could not be loaded. Please try again.';
            dialogBody.appendChild(message);
            showToast(error.message || 'Record details could not be loaded.');
        }
    }

    document.addEventListener('click', (event) => {
        const snapshotLink = event.target.closest('[data-snapshot-detail-link]');
        if (snapshotLink) {
            event.preventDefault();
            openDetail(snapshotLink.href, 'snapshot', snapshotLink);
            return;
        }
        const row = event.target.closest('[data-snapshot-detail]');
        if (row && !event.target.closest('a, button, summary')) {
            openDetail(row.dataset.snapshotDetail, 'snapshot', row);
            return;
        }
        const interventionButton = event.target.closest('[data-intervention-detail]');
        if (interventionButton) {
            openDetail(interventionButton.dataset.interventionDetail, 'intervention', interventionButton);
        }
    });

    document.addEventListener('keydown', (event) => {
        const row = event.target.closest('[data-snapshot-detail]');
        if (row && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            openDetail(row.dataset.snapshotDetail, 'snapshot', row);
        }
    });

    document.querySelector('[data-dialog-close]')?.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
        if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
    });

    document.querySelector('[data-dismiss-notice]')?.addEventListener('click', (event) => {
        event.currentTarget.closest('[data-progress-notice]')?.remove();
    });

    const timelineItems = [...document.querySelectorAll('[data-timeline-item]')];
    const showMore = document.querySelector('[data-show-more]');
    const visibleCount = 8;
    let timelineVisible = visibleCount;
    function updateTimeline() {
        timelineItems.forEach((item, index) => {
            item.hidden = index >= timelineVisible;
        });
        document.querySelectorAll('[data-timeline-month]').forEach((month) => {
            month.hidden = !month.querySelector('[data-timeline-item]:not([hidden])');
        });
        if (showMore) {
            showMore.hidden = timelineVisible >= timelineItems.length;
            const remaining = Math.max(0, timelineItems.length - timelineVisible);
            showMore.textContent = remaining
                ? `Show more (${Math.min(visibleCount, remaining)})`
                : 'Show more';
        }
    }
    if (showMore) {
        showMore.addEventListener('click', () => {
            timelineVisible += visibleCount;
            updateTimeline();
        });
        updateTimeline();
    }
})();
