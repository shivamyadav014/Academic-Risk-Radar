(() => {
    'use strict';

    const toast = document.querySelector('.mentoring-toast');
    const cancelDialog = document.getElementById('mentoring-cancel-dialog');
    const sessionDialog = document.getElementById('mentoring-session-dialog');
    if (!toast) return;

    let toastTimer;
    const showToast = (message) => {
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => {
            toast.hidden = true;
        }, 4000);
    };

    const openDialog = (dialog, opener) => {
        if (!dialog || typeof dialog.showModal !== 'function') {
            showToast('Details are not available in this browser.');
            return;
        }
        dialog._mentoringOpener = opener;
        dialog.showModal();
    };

    [cancelDialog, sessionDialog].forEach((dialog) => {
        if (!dialog) return;
        dialog.addEventListener('close', () => {
            const opener = dialog._mentoringOpener;
            dialog._mentoringOpener = null;
            if (opener && opener.isConnected) opener.focus();
        });
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog) dialog.close();
        });
    });

    document.addEventListener('click', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;

        const cancelButton = target.closest('[data-open-cancel-dialog]');
        if (cancelButton) {
            openDialog(cancelDialog, cancelButton);
            return;
        }

        const sessionButton = target.closest('[data-open-session-dialog]');
        if (sessionButton && sessionDialog) {
            const setText = (selector, value, fallback) => {
                const element = sessionDialog.querySelector(selector);
                if (element) element.textContent = value || fallback;
            };
            const type = sessionButton.dataset.sessionType || 'Session';
            setText('[data-session-dialog-title]', `${type} details`, 'Session summary');
            setText('[data-session-dialog-mentor]', sessionButton.dataset.sessionMentor, 'Not recorded');
            setText('[data-session-dialog-type]', type, 'Session');
            setText('[data-session-dialog-date]', sessionButton.dataset.sessionDate, '—');
            setText('[data-session-dialog-status]', sessionButton.dataset.sessionStatus, '—');
            const followUpRow = sessionDialog.querySelector('[data-session-dialog-follow-up-row]');
            if (followUpRow) {
                followUpRow.hidden = !sessionButton.dataset.sessionFollowUp;
            }
            const followUpLabel = sessionDialog.querySelector('[data-session-dialog-follow-up-label]');
            if (followUpLabel) {
                followUpLabel.textContent = sessionButton.dataset.sessionFollowUpLabel || 'Follow-up';
            }
            setText(
                '[data-session-dialog-follow-up]',
                sessionButton.dataset.sessionFollowUp,
                '—',
            );
            setText(
                '[data-session-dialog-summary]',
                sessionButton.dataset.sessionSummary,
                'No summary was recorded.',
            );
            openDialog(sessionDialog, sessionButton);
            return;
        }

        const closeButton = target.closest('[data-close-dialog]');
        if (closeButton) {
            const dialog = closeButton.closest('dialog');
            if (dialog && dialog.open) dialog.close();
        }
    });

    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        const openDialogElement = [cancelDialog, sessionDialog].find((dialog) => dialog && dialog.open);
        if (openDialogElement) {
            event.preventDefault();
            openDialogElement.close();
        }
    });

    document.addEventListener('submit', async (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || !form.matches('[data-mentoring-async]')) return;
        event.preventDefault();

        const submitButton = form.querySelector('button[type="submit"]');
        if (submitButton) submitButton.disabled = true;
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                body: new FormData(form),
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            const result = await response.json();
            showToast(result.message || 'The request could not be completed.');
            if (response.ok && result.ok) {
                window.setTimeout(() => window.location.reload(), 1200);
            } else if (submitButton) {
                submitButton.disabled = false;
            }
        } catch (_error) {
            showToast('Could not reach the server. Please try again.');
            if (submitButton) submitButton.disabled = false;
        }
    });
})();
