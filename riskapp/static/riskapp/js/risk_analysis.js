(() => {
    'use strict';

    const dataElement = document.getElementById('risk-analysis-data');
    const toast = document.querySelector('[data-risk-toast]');
    const dialog = document.getElementById('risk-calculation-dialog');
    if (!dataElement || !toast) return;

    const config = JSON.parse(dataElement.textContent);
    let toastTimer;

    const showToast = (message) => {
        toast.textContent = message;
        toast.hidden = false;
        window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => {
            toast.hidden = true;
        }, 4000);
    };

    if (config.toastMessage) showToast(config.toastMessage);

    document.addEventListener('click', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        if (target.closest('[data-open-risk-calculation]') && dialog) {
            if (typeof dialog.showModal === 'function') dialog.showModal();
            else showToast('Calculation details are shown in the page guidance.');
        }
        if (target.closest('[data-close-risk-dialog]') && dialog) dialog.close();
        if (target.closest('[data-dismiss-risk-quality]')) {
            const banner = target.closest('[data-risk-quality-banner]');
            if (banner) banner.hidden = true;
        }
    });

    if (dialog) {
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog) dialog.close();
        });
    }

    const form = document.querySelector('[data-risk-review-form]');
    if (!form) return;
    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        const factorSelect = form.querySelector('select[name="factor"]');
        const csrf = form.querySelector('input[name="csrfmiddlewaretoken"]');
        const selectedOption = factorSelect.options[factorSelect.selectedIndex];
        if (button) button.disabled = true;
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                headers: {
                    Accept: 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                    'X-CSRFToken': csrf ? csrf.value : ''
                },
                body: new URLSearchParams(new FormData(form)),
                credentials: 'same-origin'
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.message || 'The data review request could not be completed.');
            showToast(payload.message || 'Data review requested.');
            if (selectedOption) {
                selectedOption.disabled = true;
                selectedOption.textContent = `${selectedOption.textContent.replace(' (request pending)', '')} (request pending)`;
            }
            form.querySelector('textarea[name="message"]').value = '';
            const nextOption = Array.from(factorSelect.options).find((option) => !option.disabled);
            if (nextOption) factorSelect.value = nextOption.value;
        } catch (error) {
            showToast(error.message || 'The data review request could not be completed.');
        } finally {
            if (button) button.disabled = false;
        }
    });
})();
