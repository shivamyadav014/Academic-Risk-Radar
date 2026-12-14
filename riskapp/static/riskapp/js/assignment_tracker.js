(() => {
    'use strict';

    const dataElement = document.getElementById('tracker-data');
    const dialog = document.getElementById('assignment-detail-dialog');
    const toast = document.querySelector('[data-tracker-toast]');
    const search = document.getElementById('assignment-search');
    if (!dataElement || !dialog || !toast) return;

    const config = JSON.parse(dataElement.textContent);
    const title = dialog.querySelector('[data-assignment-title]');
    const course = dialog.querySelector('[data-assignment-course]');
    const status = dialog.querySelector('[data-assignment-status]');
    const due = dialog.querySelector('[data-assignment-due]');
    const submitted = dialog.querySelector('[data-assignment-submitted]');
    const timing = dialog.querySelector('[data-assignment-timing]');
    const noteForm = dialog.querySelector('[data-note-form]');
    const noteField = noteForm.querySelector('textarea[name="text"]');
    const extensionForm = dialog.querySelector('[data-extension-form]');
    let toastTimer;

    const formatDate = (value) => {
        if (!value) return '—';
        const [year, month, day] = value.split('-').map(Number);
        return new Intl.DateTimeFormat(undefined, {
            month: 'short',
            day: 'numeric',
            year: 'numeric'
        }).format(new Date(year, month - 1, day));
    };

    const showToast = (message) => {
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => {
            toast.hidden = true;
        }, 4000);
    };

    const assignmentUrl = (id, action) => `${config.endpointBase}${id}/${action}/`;

    const openAssignment = async (id) => {
        try {
            const response = await fetch(assignmentUrl(id, 'detail'), {
                headers: { Accept: 'application/json' },
                credentials: 'same-origin'
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || 'Could not load assignment details.');

            title.textContent = payload.title;
            course.textContent = `${payload.course} · ${payload.courseName}`;
            status.textContent = payload.statusLabel;
            status.className = `tracker-status-pill tracker-status-pill--${payload.status}`;
            due.textContent = formatDate(payload.dueDate);
            submitted.textContent = formatDate(payload.submittedOn);
            timing.textContent = payload.timing;
            noteField.value = payload.note;
            noteForm.action = assignmentUrl(id, 'note');
            extensionForm.action = assignmentUrl(id, 'extension');
            extensionForm.hidden = payload.submitted;
            dialog.showModal();
        } catch (error) {
            showToast(error.message || 'Could not load assignment details.');
        }
    };

    const submitForm = async (form, successMessage) => {
        const csrf = form.querySelector('input[name="csrfmiddlewaretoken"]');
        const button = form.querySelector('button[type="submit"]');
        if (button) button.disabled = true;
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                headers: {
                    'Accept': 'application/json',
                    'X-CSRFToken': csrf ? csrf.value : ''
                },
                body: new URLSearchParams(new FormData(form)),
                credentials: 'same-origin'
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || 'The request could not be completed.');
            showToast(payload.message || successMessage);
            return payload;
        } catch (error) {
            showToast(error.message || 'The request could not be completed.');
            return null;
        } finally {
            if (button) button.disabled = false;
        }
    };

    document.addEventListener('click', (event) => {
        const closeButton = event.target.closest('[data-dialog-close]');
        if (closeButton) {
            dialog.close();
            return;
        }
        const assignmentTarget = event.target.closest('[data-assignment-id]');
        if (assignmentTarget) {
            openAssignment(assignmentTarget.dataset.assignmentId);
            return;
        }
        const row = event.target.closest('[data-assignment-row]');
        if (row) openAssignment(row.dataset.assignmentId);
    });

    document.addEventListener('keydown', (event) => {
        const row = event.target.closest('[data-assignment-row]');
        if (row && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            openAssignment(row.dataset.assignmentId);
            return;
        }
        const assignmentTarget = event.target.closest('[data-assignment-id]');
        if (
            assignmentTarget
            && assignmentTarget.tagName.toLowerCase() !== 'tr'
            && (event.key === 'Enter' || event.key === ' ')
        ) {
            event.preventDefault();
            openAssignment(assignmentTarget.dataset.assignmentId);
            return;
        }
        const target = event.target;
        const isTyping = target instanceof HTMLElement
            && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
        if (event.key === config.searchShortcut && !isTyping && search) {
            event.preventDefault();
            search.focus();
        }
    });

    noteForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const result = await submitForm(noteForm, 'Your note was saved.');
        if (result && result.saved) showToast('Your note was saved.');
    });

    extensionForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const result = await submitForm(extensionForm, 'Your request was saved.');
        if (result && result.requested) extensionForm.hidden = true;
    });

    dialog.addEventListener('click', (event) => {
        if (event.target === dialog) dialog.close();
    });
})();
