(() => {
    'use strict';

    const dataElement = document.getElementById('lms-activity-data');
    const dialog = document.getElementById('lms-record-dialog');
    const toast = document.querySelector('[data-lms-toast]');
    if (!dataElement || !dialog || !toast) return;

    const config = JSON.parse(dataElement.textContent);
    const search = document.getElementById('lms-search');
    const toastMessage = (message) => {
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toast.timerId);
        toast.timerId = window.setTimeout(() => {
            toast.hidden = true;
        }, 4000);
    };

    const setDialogText = (selector, value) => {
        const element = dialog.querySelector(selector);
        if (element) element.textContent = value || '—';
    };

    const openRecord = (row) => {
        setDialogText('[data-lms-dialog-course]', `${row.dataset.course} activity`);
        setDialogText('[data-lms-dialog-course-name]', `${row.dataset.course} · ${row.dataset.courseName}`);
        setDialogText('[data-lms-dialog-date]', row.dataset.date);
        setDialogText('[data-lms-dialog-logins]', row.dataset.logins);
        setDialogText('[data-lms-dialog-views]', row.dataset.views);
        setDialogText('[data-lms-dialog-status]', row.dataset.status);
        if (typeof dialog.showModal !== 'function') {
            toastMessage('Activity details are not available in this browser.');
            return;
        }
        dialog.showModal();
    };

    document.addEventListener('click', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        if (target.closest('[data-dialog-close]')) {
            dialog.close();
            return;
        }
        const row = target.closest('[data-lms-row]');
        if (row) openRecord(row);

        const dismissButton = target.closest('[data-dismiss-sync]');
        if (dismissButton) {
            dismissButton.closest('[data-lms-sync-banner]')?.remove();
        }
    });

    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && dialog.open) {
            event.preventDefault();
            dialog.close();
            return;
        }
        const target = event.target;
        if (!(target instanceof Element)) return;
        const row = target.closest('[data-lms-row]');
        if (row && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            openRecord(row);
            return;
        }
        const isTyping = target instanceof HTMLElement
            && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
        if (event.key === config.searchShortcut && !isTyping && search) {
            event.preventDefault();
            search.focus();
        }
    });

    dialog.addEventListener('click', (event) => {
        if (event.target === dialog) dialog.close();
    });
})();
