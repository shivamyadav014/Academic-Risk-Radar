(() => {
    'use strict';

    const configNode = document.getElementById('recommended-actions-data');
    if (!configNode) return;

    const config = JSON.parse(configNode.textContent || '{}');
    const toast = document.querySelector('[data-recommended-toast]');
    const feedbackDialog = document.getElementById('recommended-feedback-dialog');
    let toastTimer;

    function showToast(message) {
        if (!toast || !message) return;
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => { toast.hidden = true; }, 3500);
    }

    function csrfFor(form) {
        return form.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
    }

    async function postForm(form) {
        const response = await fetch(form.action, {
            method: 'POST',
            body: new URLSearchParams(new FormData(form)),
            credentials: 'same-origin',
            headers: {
                Accept: 'application/json',
                'X-Requested-With': 'XMLHttpRequest',
                'X-CSRFToken': csrfFor(form)
            }
        });
        const data = await response.json();
        if (!response.ok) throw Object.assign(new Error(data.error || data.message), { response });
        return data;
    }

    function updateSummary(summary) {
        const values = {
            todo: summary.todo_count,
            'in-progress': summary.in_progress_count,
            completed: summary.completed_count,
            due: summary.due_this_week_count
        };
        Object.entries(values).forEach(([name, value]) => {
            const target = document.querySelector(`[data-count-${name}]`);
            if (target) target.textContent = value;
        });
        const ring = document.querySelector('[data-progress-ring]');
        if (ring) ring.setAttribute('stroke-dashoffset', summary.progress_offset);
        const score = document.querySelector('.recommended-progress-ring .tracker-gauge__score');
        if (score) score.textContent = `${summary.completed_count}/${summary.total_count}`;
        const label = document.querySelector('.recommended-progress-ring');
        if (label) {
            label.setAttribute(
                'aria-label',
                `${summary.progress_label}. ${summary.message}`
            );
        }
        const message = document.querySelector('[data-progress-message]');
        if (message) message.textContent = summary.message;
    }

    function createStatusForm(card, status, label) {
        const form = document.createElement('form');
        form.method = 'post';
        form.action = card.dataset.statusUrl;
        form.dataset.recommendedStatusForm = '';
        form.dataset.targetStatus = status;
        const csrf = document.createElement('input');
        csrf.type = 'hidden';
        csrf.name = 'csrfmiddlewaretoken';
        csrf.value = card.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
        form.appendChild(csrf);
        const statusInput = document.createElement('input');
        statusInput.type = 'hidden';
        statusInput.name = 'status';
        statusInput.value = status;
        form.appendChild(statusInput);
        [['status', config.statusFilter || 'all'], ['factor', config.factorFilter || 'all'], ['sort', config.sortFilter || 'priority']]
            .forEach(([name, value]) => {
                const input = document.createElement('input');
                input.type = 'hidden';
                input.name = `return_${name}`;
                input.value = value;
                form.appendChild(input);
            });
        const button = document.createElement('button');
        button.type = 'submit';
        button.className = status === 'in_progress' || status === 'done'
            ? 'student-primary-button'
            : 'student-secondary-button';
        button.textContent = label;
        form.appendChild(button);
        return form;
    }

    function updateControls(card, status) {
        const controls = card.querySelector('[data-action-controls]');
        if (!controls) return;
        controls.replaceChildren();
        const choices = {
            todo: [['in_progress', 'Start'], ['skipped', 'Not now']],
            in_progress: [['done', 'Mark as done'], ['skipped', 'Not now']],
            done: [['todo', 'Undo']],
            skipped: [['todo', 'Undo']]
        };
        const labels = {
            todo: 'To do',
            in_progress: 'In progress',
            done: 'Completed',
            skipped: 'Skipped'
        };
        (choices[status] || []).forEach(([next, label]) => {
            controls.appendChild(createStatusForm(card, next, label));
        });
        const feedbackButton = document.createElement('button');
        feedbackButton.type = 'button';
        feedbackButton.className = 'recommended-feedback-open';
        feedbackButton.textContent = 'Tell us why';
        feedbackButton.dataset.feedbackOpen = '';
        feedbackButton.dataset.feedbackUrl = card.dataset.feedbackUrl || '';
        feedbackButton.dataset.feedbackFactor = card.dataset.actionFactor || '';
        controls.appendChild(feedbackButton);
        const pill = card.querySelector('[data-action-status-pill]');
        if (pill) {
            pill.className = `recommended-status-pill recommended-status-pill--${status}`;
            pill.textContent = labels[status];
        }
        card.className = card.className.replace(/recommended-action-card--(?:todo|in_progress|done|skipped)/g, '').trim();
        card.classList.add(`recommended-action-card--${status}`);
        card.dataset.actionStatus = status;
        const meta = card.querySelector('.recommended-action-meta');
        if (meta) {
            meta.querySelectorAll('[data-completed-date]').forEach((completed) => completed.remove());
        }
    }

    function updateStartHere(startHere) {
        const panel = document.querySelector('[data-start-here]');
        if (!panel) return;
        const heading = panel.querySelector('[data-start-heading]');
        const reason = panel.querySelector('[data-start-reason]');
        const due = panel.querySelector('[data-start-due]');
        const controls = panel.querySelector('[data-start-action-control]');
        if (!startHere) {
            if (heading) heading.textContent = 'Your current suggestions are complete or set aside.';
            if (reason) reason.textContent = 'You can undo a previous choice whenever you are ready.';
            if (due) due.hidden = true;
            if (controls) controls.replaceChildren();
            panel.removeAttribute('data-start-id');
            return;
        }
        panel.dataset.startId = startHere.id;
        panel.dataset.startStatus = startHere.status;
        if (heading) heading.textContent = `${startHere.factor} · ${startHere.advice}`;
        if (reason) reason.textContent =
            `Because ${startHere.factor} is your largest open influence right now (${startHere.points_label} points in the latest stored score).`;
        if (due) {
            due.hidden = !startHere.due_date_label;
            due.textContent = startHere.due_date_label ? `Try to finish by ${startHere.due_date_label}` : '';
        }
        if (!controls) return;
        controls.replaceChildren();
        if (startHere.status === 'todo') {
            const form = document.createElement('form');
            form.method = 'post';
            form.action = startHere.status_url;
            form.dataset.recommendedStatusForm = '';
            form.dataset.targetStatus = 'in_progress';
            const csrf = document.createElement('input');
            csrf.type = 'hidden';
            csrf.name = 'csrfmiddlewaretoken';
            csrf.value = document.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
            form.appendChild(csrf);
            const statusInput = document.createElement('input');
            statusInput.type = 'hidden';
            statusInput.name = 'status';
            statusInput.value = 'in_progress';
            form.appendChild(statusInput);
            [['return_status', config.statusFilter || 'all'], ['return_factor', config.factorFilter || 'all'], ['return_sort', config.sortFilter || 'priority']]
                .forEach(([name, value]) => {
                    const input = document.createElement('input');
                    input.type = 'hidden';
                    input.name = name;
                    input.value = value;
                    form.appendChild(input);
                });
            const button = document.createElement('button');
            button.type = 'submit';
            button.className = 'student-primary-button';
            button.textContent = 'Start this step';
            form.appendChild(button);
            controls.appendChild(form);
        } else {
            const link = document.createElement('a');
            link.className = 'student-primary-button';
            link.href = `#recommended-action-${startHere.id}`;
            link.textContent = 'Continue this step';
            controls.appendChild(link);
        }
        const mentoring = document.createElement('a');
        mentoring.className = 'student-secondary-button';
        mentoring.href = document.querySelector('.recommended-support-card .student-primary-button')?.href || '/student/mentoring/';
        mentoring.textContent = 'Request mentoring';
        controls.appendChild(mentoring);
    }

    function applyActiveFiltersToCard(card, status) {
        const statusMatches = !config.statusFilter || config.statusFilter === 'all'
            || config.statusFilter === status;
        const factorMatches = !config.factorFilter || config.factorFilter === 'all'
            || config.factorFilter === card.dataset.actionFactor;
        if (!statusMatches || !factorMatches) {
            card.hidden = true;
        } else {
            card.hidden = false;
        }
        const list = card.closest('[data-action-list]');
        if (!list) return;
        const visibleCards = Array.from(list.querySelectorAll('[data-action-card]'))
            .filter((item) => !item.hidden);
        const count = document.querySelector('.recommended-list-heading .student-record-count');
        if (count) count.textContent = `${visibleCards.length} shown`;
        let empty = list.querySelector('[data-filter-empty]');
        if (!visibleCards.length) {
            if (!empty) {
                empty = document.createElement('div');
                empty.className = 'recommended-empty-state';
                empty.dataset.filterEmpty = '';
                empty.innerHTML =
                    '<p>No steps match. Choose All.</p>' +
                    `<a class="tracker-filter-chip" href="${window.location.pathname}">All</a>`;
                list.appendChild(empty);
            }
        } else if (empty) {
            empty.remove();
        }
    }

    document.addEventListener('submit', async (event) => {
        const statusForm = event.target.closest('[data-recommended-status-form]');
        const noteForm = event.target.closest('[data-recommended-note-form]');
        const feedbackForm = event.target.closest('[data-recommended-feedback-form]');
        const form = statusForm || noteForm || feedbackForm;
        if (!form) return;
        event.preventDefault();
        try {
            const data = await postForm(form);
            if (statusForm) {
                const card = statusForm.closest('[data-action-card]');
                if (card && data.action) {
                    card.dataset.statusUrl = data.action.status_url;
                    updateControls(card, data.action.status);
                    if (data.action.status === 'done' && data.action.completed_at_label) {
                        const meta = card.querySelector('.recommended-action-meta');
                        if (meta) {
                            const completed = document.createElement('time');
                            completed.dataset.completedDate = '';
                            completed.textContent = `Completed on ${data.action.completed_at_label}`;
                            meta.prepend(completed);
                        }
                    }
                    applyActiveFiltersToCard(card, data.action.status);
                }
                updateSummary(data.summary);
                updateStartHere(data.start_here);
            }
            showToast(data.message);
            if (feedbackForm && feedbackDialog?.open) feedbackDialog.close();
        } catch (error) {
            if (!error.response) {
                HTMLFormElement.prototype.submit.call(form);
                return;
            }
            showToast(error.message || 'That could not be saved. Please try again.');
        }
    });

    document.querySelector('[data-recommended-sort]')?.addEventListener('change', (event) => {
        event.currentTarget.form.requestSubmit();
    });

    document.addEventListener('click', (event) => {
        const feedbackButton = event.target.closest('[data-feedback-open]');
        if (feedbackButton && feedbackDialog) {
            const form = feedbackDialog.querySelector('[data-recommended-feedback-form]');
            const label = feedbackDialog.querySelector('[data-feedback-action-label]');
            form.reset();
            form.action = feedbackButton.dataset.feedbackUrl;
            if (label) label.textContent = `For: ${feedbackButton.dataset.feedbackFactor}`;
            feedbackDialog.showModal();
            return;
        }
        if (event.target.closest('[data-feedback-close]') && feedbackDialog?.open) {
            feedbackDialog.close();
        }
        if (event.target.closest('[data-dismiss-recommended-notice]')) {
            const notice = document.querySelector('[data-recommended-data-notice]');
            if (notice) {
                notice.hidden = true;
                try { window.sessionStorage.setItem('recommended-actions-notice-dismissed', '1'); } catch (_) {}
            }
        }
        const assistantButton = event.target.closest('[data-open-academic-assistant]');
        if (assistantButton) {
            const launcher = document.querySelector('[data-chatbot-toggle]');
            if (launcher) launcher.click();
        }
        const weekAction = event.target.closest('[data-week-action]');
        if (weekAction) {
            const card = document.getElementById(`recommended-action-${weekAction.dataset.weekAction}`);
            if (card) {
                card.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'center' });
                card.classList.add('is-highlighted');
                window.setTimeout(() => card.classList.remove('is-highlighted'), 1800);
            }
        }
    });

    const notice = document.querySelector('[data-recommended-data-notice]');
    if (notice) {
        try {
            if (window.sessionStorage.getItem('recommended-actions-notice-dismissed') === '1') notice.hidden = true;
        } catch (_) {}
    }
    if (config.toastMessage) showToast(config.toastMessage);
})();
