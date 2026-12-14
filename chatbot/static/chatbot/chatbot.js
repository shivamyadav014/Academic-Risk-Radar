(() => {
    const root = document.querySelector('[data-chatbot-root]');
    if (!root) return;

    const panel = root.querySelector('[data-chatbot-panel]');
    const toggle = root.querySelector('[data-chatbot-toggle]');
    const input = root.querySelector('#chatbot-input');
    const form = root.querySelector('[data-chatbot-form]');
    const messages = root.querySelector('[data-chatbot-messages]');
    const welcome = root.querySelector('[data-chatbot-welcome]');
    const suggestions = root.querySelector('[data-chatbot-suggestions]');
    const historyPanel = root.querySelector('[data-chatbot-history]');
    const historyList = root.querySelector('[data-chatbot-conversation-list]');
    const historyEmpty = root.querySelector('[data-chatbot-history-empty]');
    const historyToggle = root.querySelector('[data-chatbot-history-toggle]');
    const errorBox = root.querySelector('[data-chatbot-error]');
    const retryButton = root.querySelector('[data-chatbot-retry]');
    const typing = root.querySelector('[data-chatbot-typing]');
    const sendButton = root.querySelector('[data-chatbot-send]');
    const clearButton = root.querySelector('[data-chatbot-clear]');
    const apiUrl = root.dataset.conversationsUrl;
    const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
    let activeConversation = null;
    let lastAttempt = null;
    let sending = false;

    function setPanel(open) {
        panel.hidden = !open;
        toggle.setAttribute('aria-expanded', String(open));
        if (open) input.focus();
        else toggle.focus();
    }

    function clearMessages() {
        messages.replaceChildren();
        if (welcome) {
            welcome.hidden = false;
            messages.append(welcome);
        }
        suggestions.hidden = false;
    }

    function appendMessage(role, text) {
        if (welcome) welcome.hidden = true;
        suggestions.hidden = true;
        const bubble = document.createElement('p');
        bubble.className = `chatbot-message chatbot-message--${role}`;
        bubble.textContent = text;
        messages.append(bubble);
        messages.scrollTop = messages.scrollHeight;
    }

    function showError(text) {
        errorBox.textContent = text;
        errorBox.hidden = false;
        retryButton.hidden = !lastAttempt;
    }

    function resetError() {
        errorBox.textContent = '';
        errorBox.hidden = true;
        retryButton.hidden = true;
    }

    function csrfHeaders() {
        return {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrfInput.value,
        };
    }

    async function request(url, options = {}) {
        const response = await fetch(url, {
            credentials: 'same-origin',
            ...options,
        });
        const payload = response.status === 204 ? {} : await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(payload.error || 'The request could not be completed.');
        }
        return payload;
    }

    async function refreshHistory() {
        const payload = await request(apiUrl);
        historyList.replaceChildren();
        const conversations = payload.conversations || [];
        historyEmpty.hidden = conversations.length > 0;
        conversations.forEach((conversation) => {
            const item = document.createElement('li');
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = conversation.title || 'New conversation';
            button.addEventListener('click', () => openConversation(conversation.id));
            item.append(button);
            historyList.append(item);
        });
    }

    async function openConversation(id) {
        try {
            const payload = await request(`${apiUrl}${encodeURIComponent(id)}/`);
            activeConversation = payload.conversation.id;
            clearButton.disabled = false;
            clearMessages();
            (payload.messages || []).forEach((message) => appendMessage(message.role, message.content));
            historyPanel.hidden = true;
            historyToggle.setAttribute('aria-expanded', 'false');
            input.focus();
        } catch (error) {
            showError(error.message);
        }
    }

    async function createConversation() {
        const payload = await request(apiUrl, {
            method: 'POST',
            headers: csrfHeaders(),
            body: JSON.stringify({}),
        });
        activeConversation = payload.conversation.id;
        clearButton.disabled = false;
        await refreshHistory();
        return activeConversation;
    }

    function newClientMessageId() {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
            return window.crypto.randomUUID();
        }
        return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    }

    async function sendAttempt(attempt) {
        if (sending) return;
        sending = true;
        sendButton.disabled = true;
        root.querySelectorAll('.chatbot-toolbar button').forEach((button) => {
            button.disabled = true;
        });
        typing.hidden = false;
        resetError();
        try {
            if (!activeConversation) await createConversation();
            const payload = await request(
                `${apiUrl}${encodeURIComponent(activeConversation)}/messages/`,
                {
                    method: 'POST',
                    headers: csrfHeaders(),
                    body: JSON.stringify({
                        message: attempt.text,
                        client_message_id: attempt.id,
                    }),
                },
            );
            if (!attempt.rendered) appendMessage('user', payload.user_message.content);
            appendMessage('assistant', payload.assistant_message.content);
            lastAttempt = null;
            retryButton.hidden = true;
            await refreshHistory();
        } catch (error) {
            if (!attempt.rendered) {
                appendMessage('user', attempt.text);
                attempt.rendered = true;
            }
            lastAttempt = attempt;
            showError(error.message);
        } finally {
            sending = false;
            sendButton.disabled = false;
            root.querySelectorAll('.chatbot-toolbar button').forEach((button) => {
                button.disabled = button === clearButton && !activeConversation;
            });
            typing.hidden = true;
            input.focus();
        }
    }

    toggle.addEventListener('click', () => setPanel(panel.hidden));
    root.querySelector('[data-chatbot-close]').addEventListener('click', () => setPanel(false));
    root.querySelector('[data-chatbot-new]').addEventListener('click', () => {
        activeConversation = null;
        clearButton.disabled = true;
        clearMessages();
        resetError();
        input.focus();
    });
    historyToggle.addEventListener('click', async () => {
        const open = historyPanel.hidden;
        historyPanel.hidden = !open;
        historyToggle.setAttribute('aria-expanded', String(open));
        if (open) {
            try {
                await refreshHistory();
            } catch (error) {
                showError(error.message);
            }
        }
    });
    clearButton.addEventListener('click', async () => {
        if (!activeConversation || sending) return;
        try {
            await request(`${apiUrl}${encodeURIComponent(activeConversation)}/`, {
                method: 'DELETE',
                headers: csrfHeaders(),
            });
            activeConversation = null;
            clearButton.disabled = true;
            clearMessages();
            resetError();
            await refreshHistory();
            input.focus();
        } catch (error) {
            showError(error.message);
        }
    });
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        const text = input.value.trim();
        if (!text || text.length > 2000) return;
        input.value = '';
        lastAttempt = { text, id: newClientMessageId(), rendered: false };
        sendAttempt(lastAttempt);
    });
    retryButton.addEventListener('click', () => {
        if (lastAttempt) sendAttempt(lastAttempt);
    });
    suggestions.addEventListener('click', (event) => {
        const button = event.target.closest('[data-chatbot-suggestion]');
        if (!button) return;
        input.value = button.textContent.trim();
        form.requestSubmit();
    });
    input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            form.requestSubmit();
        }
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && !panel.hidden) setPanel(false);
    });
    document.addEventListener('click', (event) => {
        if (!panel.hidden && !root.contains(event.target)) setPanel(false);
    });
})();
