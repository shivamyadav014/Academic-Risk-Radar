(() => {
    const root = document.documentElement;
    const sidebar = document.getElementById('main-sidebar');
    const mobileNavButton = document.querySelector('.mobile-nav-toggle');
    const sidebarBackdrop = document.querySelector('[data-sidebar-close]');
    const collapseButton = document.querySelector('.sidebar-collapse-toggle');
    const themeButtons = document.querySelectorAll('.theme-toggle');
    const palette = document.getElementById('command-palette');
    const paletteInput = document.getElementById('command-palette-input');
    const shortcutsDialog = document.getElementById('keyboard-shortcuts');
    const topbarPopovers = Array.from(document.querySelectorAll('.topbar-popover'));

    const notificationRegion = document.querySelector('[data-notification-poll]');
    if (notificationRegion) {
        let latestNotificationId = Number(notificationRegion.dataset.latestId || 0);
        let pollingNotifications = false;

        const showNotification = (notification, inboxUrl) => {
            const toast = document.createElement('article');
            toast.className = 'notification-toast';
            const content = document.createElement('div');
            const title = document.createElement('strong');
            const message = document.createElement('p');
            const link = document.createElement('a');
            const dismiss = document.createElement('button');
            title.textContent = notification.title;
            message.textContent = notification.message;
            link.href = inboxUrl;
            link.textContent = 'View inbox';
            dismiss.type = 'button';
            dismiss.setAttribute('aria-label', 'Dismiss notification');
            dismiss.textContent = 'Dismiss';
            content.append(title, message, link);
            toast.append(content, dismiss);
            dismiss.addEventListener('click', () => toast.remove());
            notificationRegion.append(toast);
            window.setTimeout(() => toast.remove(), 10000);
        };

        const pollNotifications = async () => {
            if (pollingNotifications || document.hidden) return;
            pollingNotifications = true;
            try {
                const url = new URL(notificationRegion.dataset.updatesUrl, window.location.href);
                url.searchParams.set('after', String(latestNotificationId));
                const response = await fetch(url, {
                    credentials: 'same-origin',
                    headers: { Accept: 'application/json' },
                    cache: 'no-store',
                });
                if (!response.ok) throw new Error(`Notification polling failed (${response.status}).`);
                const payload = await response.json();
                if (!Number.isInteger(payload.latest_id) || !Array.isArray(payload.notifications)) {
                    throw new Error('Notification polling returned an invalid response.');
                }
                latestNotificationId = payload.latest_id;
                const badge = document.getElementById('notification-count');
                if (badge && Number.isInteger(payload.unread_count)) {
                    badge.textContent = String(payload.unread_count);
                    badge.hidden = payload.unread_count === 0;
                    badge.setAttribute('aria-label', `${payload.unread_count} unread notifications`);
                }
                payload.notifications.forEach((notification) => {
                    showNotification(notification, payload.inbox_url);
                });
            } catch (error) {
                console.warn('New notifications could not be checked.', error);
            } finally {
                pollingNotifications = false;
            }
        };

        window.setInterval(pollNotifications, 20000);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) pollNotifications();
        });
    }

    document.addEventListener('click', (event) => {
        if (!(event.target instanceof Node)) return;
        topbarPopovers.forEach((popover) => {
            if (popover.open && !popover.contains(event.target)) popover.open = false;
        });
    });

    const dashboardDataNotice = document.querySelector('[data-dashboard-data-notice]');
    if (dashboardDataNotice) {
        const studentId = document.querySelector('[data-student-id]')?.dataset.studentId || 'student';
        const storageKey = `student-dashboard-data-notice-dismissed:${studentId}`;
        try {
            if (window.sessionStorage.getItem(storageKey) === '1') {
                dashboardDataNotice.hidden = true;
            }
        } catch (_) {}
        document.addEventListener('click', (event) => {
            if (!(event.target instanceof Element)) return;
            if (!event.target.closest('[data-dismiss-dashboard-notice]')) return;
            dashboardDataNotice.hidden = true;
            try {
                window.sessionStorage.setItem(storageKey, '1');
            } catch (_) {}
        });
    }

    document.querySelectorAll('[data-password-toggle]').forEach((button) => {
        const passwordInput = button.parentElement?.querySelector('input');
        const hiddenIcon = button.querySelector('[data-password-hidden]');
        const visibleIcon = button.querySelector('[data-password-visible]');
        if (!(passwordInput instanceof HTMLInputElement) || passwordInput.type !== 'password') return;

        button.addEventListener('click', () => {
            const showPassword = passwordInput.type === 'password';
            passwordInput.type = showPassword ? 'text' : 'password';
            button.setAttribute('aria-label', showPassword ? 'Hide password' : 'Show password');
            button.setAttribute('aria-pressed', String(showPassword));
            hiddenIcon?.toggleAttribute('hidden', showPassword);
            visibleIcon?.toggleAttribute('hidden', !showPassword);
        });
    });

    document.querySelectorAll('[data-admin-user-form]').forEach((form) => {
        const roleField = form.querySelector('[name="role"]');
        const studentSection = form.querySelector('[data-student-profile]');
        const profileAction = form.querySelector('[name="student_profile_action"]');
        const existingStudentFields = form.querySelector('[data-existing-student-fields]');
        const newStudentFields = form.querySelector('[data-new-student-fields]');
        if (!(roleField instanceof HTMLSelectElement) || !studentSection) return;

        const updateStudentFields = () => {
            const isStudent = roleField.value === 'student';
            const creatingProfile = profileAction instanceof HTMLSelectElement
                && profileAction.value === 'create';
            studentSection.disabled = !isStudent;
            studentSection.hidden = !isStudent;
            if (existingStudentFields) existingStudentFields.hidden = creatingProfile;
            if (newStudentFields) newStudentFields.hidden = !creatingProfile;
        };

        roleField.addEventListener('change', updateStudentFields);
        profileAction?.addEventListener('change', updateStudentFields);
        updateStudentFields();
    });

    document.querySelectorAll('[data-account-directory]').forEach((directory) => {
        const rows = Array.from(directory.querySelectorAll('[data-account-row]'));
        const roleButtons = Array.from(document.querySelectorAll('[data-account-role-filter]'));
        const searchField = directory.querySelector('[data-account-search]');
        const countLabel = directory.querySelector('[data-account-count]');
        const emptyState = directory.querySelector('[data-account-empty]');
        let selectedRole = 'all';

        const applyAccountFilters = () => {
            const query = searchField instanceof HTMLInputElement
                ? searchField.value.trim().toLocaleLowerCase()
                : '';
            let visibleCount = 0;
            rows.forEach((row) => {
                const matchesRole = selectedRole === 'all' || row.dataset.role === selectedRole;
                const matchesSearch = !query || (row.dataset.search || '').toLocaleLowerCase().includes(query);
                row.hidden = !(matchesRole && matchesSearch);
                if (!row.hidden) visibleCount += 1;
            });
            if (countLabel) {
                countLabel.textContent = `${visibleCount} account${visibleCount === 1 ? '' : 's'} shown`;
            }
            if (emptyState) emptyState.hidden = visibleCount > 0;
            roleButtons.forEach((button) => {
                button.setAttribute('aria-pressed', String(button.dataset.accountRoleFilter === selectedRole));
            });
        };

        roleButtons.forEach((button) => {
            button.addEventListener('click', () => {
                selectedRole = button.dataset.accountRoleFilter || 'all';
                applyAccountFilters();
            });
        });
        searchField?.addEventListener('input', applyAccountFilters);
        applyAccountFilters();
    });

    document.querySelectorAll('[data-photo-carousel]').forEach((carousel) => {
        const track = carousel.querySelector('[data-photo-track]');
        const slides = Array.from(carousel.querySelectorAll('.login-photo-slide'));
        const indicators = Array.from(carousel.querySelectorAll('[data-photo-index]'));
        const previousButton = carousel.querySelector('[data-photo-previous]');
        const nextButton = carousel.querySelector('[data-photo-next]');
        const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
        if (!track || slides.length < 2) return;

        let currentIndex = 0;
        let timer;
        const interval = 7000;

        const stopTimer = () => {
            window.clearInterval(timer);
            timer = undefined;
        };
        const startTimer = () => {
            stopTimer();
            if (reducedMotion.matches || document.hidden) return;
            timer = window.setInterval(() => showSlide(currentIndex + 1), interval);
        };
        const showSlide = (index) => {
            currentIndex = (index + slides.length) % slides.length;
            track.style.transform = `translateX(-${currentIndex * 100}%)`;
            slides.forEach((slide, slideIndex) => {
                slide.setAttribute('aria-hidden', String(slideIndex !== currentIndex));
            });
            indicators.forEach((indicator, indicatorIndex) => {
                indicator.setAttribute('aria-current', String(indicatorIndex === currentIndex));
            });
            startTimer();
        };

        previousButton?.addEventListener('click', () => showSlide(currentIndex - 1));
        nextButton?.addEventListener('click', () => showSlide(currentIndex + 1));
        indicators.forEach((indicator) => {
            indicator.addEventListener('click', () => {
                showSlide(Number(indicator.dataset.photoIndex));
            });
        });
        document.addEventListener('visibilitychange', startTimer);
        reducedMotion.addEventListener('change', startTimer);
        startTimer();
    });

    try {
        const savedTheme = window.localStorage.getItem('arr-theme');
        if (!['student', 'mentor'].includes(root.dataset.role) && (savedTheme === 'dark' || savedTheme === 'light')) {
            root.dataset.theme = savedTheme;
        }
        if (['student', 'mentor', 'instructor', 'hod', 'dean', 'admin'].includes(root.dataset.role)) {
            root.dataset.theme = 'light';
        }
        if (window.localStorage.getItem('arr-sidebar-collapsed') === 'true') {
            root.dataset.sidebarCollapsed = 'true';
        }
    } catch (error) {
        console.warn('Saved display preferences could not be loaded.', error);
    }
    if (collapseButton) {
        const isCollapsed = root.dataset.sidebarCollapsed === 'true';
        const label = isCollapsed ? collapseButton.dataset.expandLabel : collapseButton.dataset.collapseLabel;
        collapseButton.setAttribute('aria-label', label);
        collapseButton.setAttribute('title', label);
    }

    const updateThemeLabel = () => {
        const isDark = root.dataset.theme === 'dark';
        themeButtons.forEach((themeButton) => {
            themeButton.setAttribute(
                'aria-label',
                isDark ? 'Switch to light theme' : 'Switch to dark theme',
            );
            themeButton.setAttribute(
                'title',
                isDark ? 'Switch to light theme' : 'Switch to dark theme',
            );
        });
    };
    updateThemeLabel();

    themeButtons.forEach((themeButton) => {
        themeButton.addEventListener('click', () => {
            root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
            updateThemeLabel();
            try {
                window.localStorage.setItem('arr-theme', root.dataset.theme);
            } catch (error) {
                console.warn('The theme changed, but could not be saved.', error);
            }
        });
    });

    const closeMobileNav = (restoreFocus = true) => {
        if (!sidebar || !mobileNavButton || sidebar.dataset.navOpen !== 'true') return;
        sidebar.dataset.navOpen = 'false';
        if (sidebarBackdrop) sidebarBackdrop.hidden = true;
        sidebar.removeAttribute('aria-modal');
        mobileNavButton.setAttribute('aria-expanded', 'false');
        if (restoreFocus) mobileNavButton.focus();
    };
    const openMobileNav = () => {
        if (!sidebar || !mobileNavButton) return;
        sidebar.dataset.navOpen = 'true';
        if (sidebarBackdrop) sidebarBackdrop.hidden = false;
        sidebar.setAttribute('aria-modal', 'true');
        mobileNavButton.setAttribute('aria-expanded', 'true');
        const firstLink = sidebar.querySelector('.nav-link');
        firstLink?.focus();
        if (firstLink && !sidebar.contains(document.activeElement)) {
            window.setTimeout(() => firstLink.focus(), 50);
        }
    };
    if (mobileNavButton && sidebar) {
        mobileNavButton.addEventListener('click', () => {
            if (sidebar.dataset.navOpen === 'true') closeMobileNav();
            else openMobileNav();
        });
        sidebarBackdrop?.addEventListener('click', () => closeMobileNav());
        sidebar.querySelectorAll('.nav-link').forEach((link) => {
            link.addEventListener('click', () => closeMobileNav(false));
        });
    }

    document.querySelectorAll('[data-privacy-banner]').forEach((banner) => {
        const key = `arr-privacy-notice:${banner.dataset.user}:${banner.dataset.version}`;
        const dismissButton = banner.querySelector('[data-privacy-dismiss]');
        try {
            banner.hidden = window.localStorage.getItem(key) === 'dismissed';
        } catch (error) {
            console.warn('Privacy banner dismissal could not be loaded.', error);
        }
        dismissButton?.addEventListener('click', () => {
            try {
                window.localStorage.setItem(key, 'dismissed');
                banner.hidden = true;
            } catch (error) {
                console.warn('Privacy banner dismissal could not be saved.', error);
            }
        });
    });

    if (collapseButton) {
        collapseButton.addEventListener('click', () => {
            const isCollapsed = root.dataset.sidebarCollapsed !== 'true';
            root.dataset.sidebarCollapsed = String(isCollapsed);
            const label = isCollapsed ? collapseButton.dataset.expandLabel : collapseButton.dataset.collapseLabel;
            collapseButton.setAttribute('aria-label', label);
            collapseButton.setAttribute('title', label);
            try {
                window.localStorage.setItem(
                    'arr-sidebar-collapsed',
                    String(isCollapsed),
                );
            } catch (error) {
                console.warn('The sidebar changed, but could not be saved.', error);
            }
        });
    }

    const openDialog = (dialog, selector) => {
        if (!(dialog instanceof HTMLDialogElement)) return;
        if (activeDrawer) closeDrawer();
        if (!dialog.open) dialog.showModal();
        dialog.querySelector(selector)?.focus();
    };

    document.querySelectorAll('[data-command-palette-open]').forEach((button) => {
        button.addEventListener('click', () => openDialog(palette, '#command-palette-input'));
    });
    document.querySelectorAll('[data-command-palette-close]').forEach((button) => {
        button.addEventListener('click', () => palette?.close());
    });
    document.querySelectorAll('[data-shortcuts-close]').forEach((button) => {
        button.addEventListener('click', () => shortcutsDialog?.close());
    });
    document.querySelectorAll('[data-shortcuts-open]').forEach((button) => {
        button.addEventListener('click', () => openDialog(shortcutsDialog, '[data-shortcuts-close]'));
    });

    if (paletteInput && palette) {
        const pagesList = palette.querySelector('[data-command-pages]');
        document.querySelectorAll('.nav-list .nav-link').forEach((source) => {
            if (!pagesList || source.getAttribute('href') === '#') return;
            const link = source.cloneNode(true);
            link.querySelector('.nav-icon')?.remove();
            link.className = '';
            link.removeAttribute('aria-current');
            const item = document.createElement('li');
            item.append(link);
            pagesList.append(item);
        });
        const pageItems = Array.from(palette.querySelectorAll('[data-command-pages] li'));
        const studentList = palette.querySelector('[data-command-students]');
        const emptyState = palette.querySelector('[data-command-empty]');
        let searchTimer;
        let studentSearchController;

        const updateEmptyState = () => {
            const visiblePages = pageItems.some((item) => !item.hidden);
            const visibleStudents = studentList?.children.length > 0;
            if (emptyState) {
                emptyState.textContent = paletteInput.dataset.emptyLabel;
                emptyState.hidden = visiblePages || visibleStudents;
            }
        };
        const setStudentResults = (results) => {
            if (!studentList) return;
            studentList.replaceChildren();
            results.forEach((result) => {
                const item = document.createElement('li');
                const link = document.createElement('a');
                link.href = result.url;
                link.textContent = result.label;
                item.append(link);
                studentList.append(item);
            });
        };
        const searchStudents = async (query) => {
            studentSearchController?.abort();
            if (!studentList || query.length < 2) {
                setStudentResults([]);
                updateEmptyState();
                return;
            }
            const url = new URL(paletteInput.dataset.studentSearchUrl, window.location.origin);
            url.searchParams.set('q', query);
            studentSearchController = new AbortController();
            try {
                const response = await fetch(url, {
                    credentials: 'same-origin',
                    headers: { Accept: 'application/json' },
                    signal: studentSearchController.signal,
                });
                if (!response.ok) throw new Error(`Student search returned HTTP ${response.status}.`);
                const data = await response.json();
                setStudentResults(data.results);
                updateEmptyState();
            } catch (error) {
                if (error.name === 'AbortError') return;
                console.error('Command palette student search failed.', error);
                setStudentResults([]);
                if (emptyState) {
                    emptyState.textContent = paletteInput.dataset.loadError;
                    emptyState.hidden = false;
                }
            }
        };

        paletteInput.addEventListener('input', () => {
            const query = paletteInput.value.trim().toLocaleLowerCase();
            pageItems.forEach((item) => {
                item.hidden = !item.textContent.toLocaleLowerCase().includes(query);
            });
            window.clearTimeout(searchTimer);
            searchTimer = window.setTimeout(() => {
                searchStudents(paletteInput.value.trim());
                updateEmptyState();
            }, 180);
            updateEmptyState();
        });
    }

    let pendingShortcut = false;
    let pendingShortcutTimer;
    document.addEventListener('keydown', (event) => {
        const target = event.target;
        const editing = target instanceof HTMLElement
            && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));
        if (palette?.open && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
            const links = Array.from(palette.querySelectorAll(
                '[data-command-pages] a, [data-command-students] a',
            )).filter((link) => link.offsetParent !== null);
            if (links.length) {
                event.preventDefault();
                const current = links.indexOf(document.activeElement);
                const direction = event.key === 'ArrowDown' ? 1 : -1;
                const next = current < 0
                    ? (direction > 0 ? 0 : links.length - 1)
                    : (current + direction + links.length) % links.length;
                links[next].focus();
            }
            return;
        }
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
            event.preventDefault();
            openDialog(palette, '#command-palette-input');
            return;
        }
        if (event.key === 'Escape') {
            const dialogWasOpen = Boolean(palette?.open || shortcutsDialog?.open);
            if (palette?.open) palette.close();
            if (shortcutsDialog?.open) shortcutsDialog.close();
            if (!dialogWasOpen) {
                const openPopovers = topbarPopovers.filter((popover) => popover.open);
                openPopovers.forEach((popover) => {
                    popover.open = false;
                });
                openPopovers[0]?.querySelector('summary')?.focus();
            }
            closeDrawer();
            closeMobileNav();
            return;
        }
        if (event.key === 'Tab' && sidebar?.dataset.navOpen === 'true') {
            const focusable = Array.from(sidebar.querySelectorAll(
                'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
            )).filter((element) => element.offsetParent !== null);
            if (focusable.length) {
                const first = focusable[0];
                const last = focusable[focusable.length - 1];
                if (event.shiftKey && (document.activeElement === first || !sidebar.contains(document.activeElement))) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && (document.activeElement === last || !sidebar.contains(document.activeElement))) {
                    event.preventDefault();
                    first.focus();
                }
            }
            return;
        }
        if (editing || palette?.open || shortcutsDialog?.open || event.altKey || event.ctrlKey || event.metaKey) return;
        if (event.key === '?') {
            event.preventDefault();
            openDialog(shortcutsDialog, '[data-shortcuts-close]');
            return;
        }
        if (event.key === '/') {
            event.preventDefault();
            const search = document.querySelector('#global-student-search');
            if (search) search.focus();
            else openDialog(palette, '#command-palette-input');
            return;
        }
        if (pendingShortcut) {
            pendingShortcut = false;
            window.clearTimeout(pendingShortcutTimer);
            if (event.key.toLowerCase() === 'i') {
                const inbox = document.querySelector('.nav-list a[href*="/alerts/"], .nav-list a[href*="/notifications/"]');
                if (inbox) window.location.assign(inbox.href);
            }
            return;
        }
        if (event.key.toLowerCase() === 'g') {
            pendingShortcut = true;
            pendingShortcutTimer = window.setTimeout(() => {
                pendingShortcut = false;
            }, 900);
            return;
        }
        if (event.key.toLowerCase() === 'j' || event.key.toLowerCase() === 'k') {
            const items = Array.from(document.querySelectorAll(
                'tbody tr a[href], [data-keyboard-list] a[href]',
            )).filter((item) => item.offsetParent !== null);
            if (!items.length) return;
            const current = items.indexOf(document.activeElement);
            const direction = event.key.toLowerCase() === 'j' ? 1 : -1;
            const next = current < 0
                ? (direction > 0 ? 0 : items.length - 1)
                : Math.max(0, Math.min(items.length - 1, current + direction));
            event.preventDefault();
            items[next].focus();
        }
    });

    document.querySelectorAll('.notification-popover').forEach((popover) => {
        popover.addEventListener('htmx:responseError', () => {
            const content = popover.querySelector('#notification-panel-content');
            if (content && paletteInput) content.textContent = paletteInput.dataset.loadError;
        });
    });

    let activeDrawer = null;
    let drawerOpener = null;
    const closeDrawer = () => {
        if (!activeDrawer) return;
        activeDrawer.hidden = true;
        activeDrawer = null;
        if (drawerOpener) drawerOpener.focus();
        drawerOpener = null;
    };

    document.querySelectorAll('[data-drawer-target]').forEach((trigger) => {
        trigger.addEventListener('click', () => {
            const drawer = document.getElementById(trigger.dataset.drawerTarget);
            if (!drawer) {
                console.error('The requested detail panel is unavailable.');
                return;
            }
            if (activeDrawer) closeDrawer();
            drawerOpener = trigger;
            activeDrawer = drawer;
            drawer.hidden = false;
            drawer.focus();
            drawer.querySelector('button, a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])')?.focus();
        });
    });

    document.querySelectorAll('.drawer').forEach((drawer) => {
        drawer.addEventListener('click', (event) => {
            if (event.target.closest('[data-drawer-close]')) closeDrawer();
        });
    });

    document.querySelectorAll('[data-modal-target]').forEach((trigger) => {
        trigger.addEventListener('click', () => {
            const modal = document.getElementById(trigger.dataset.modalTarget);
            if (!(modal instanceof HTMLDialogElement)) {
                console.error('The requested confirmation dialog is unavailable.');
                return;
            }
            modal.showModal();
            modal.querySelector('button')?.focus();
            modal.addEventListener('close', () => trigger.focus(), { once: true });
        });
    });
    document.querySelectorAll('[data-dialog-cancel]').forEach((button) => {
        button.addEventListener('click', () => button.closest('dialog')?.close());
    });

    document.querySelectorAll('.chart-card__table-toggle').forEach((toggle) => {
        toggle.addEventListener('click', () => {
            const table = document.getElementById(toggle.getAttribute('aria-controls'));
            if (!table) {
                console.error('The chart data table is unavailable.');
                return;
            }
            const expanded = toggle.getAttribute('aria-expanded') === 'true';
            const shouldExpand = !expanded;
            toggle.setAttribute('aria-expanded', String(shouldExpand));
            table.hidden = !shouldExpand;
            toggle.textContent = shouldExpand ? toggle.dataset.hideLabel : toggle.dataset.showLabel;
        });
    });

    document.querySelectorAll('[data-alert-view]').forEach((toggle) => {
        toggle.addEventListener('click', () => {
            const showCards = toggle.dataset.alertView === 'cards';
            const tableView = document.getElementById('alert-table-view');
            const cardView = document.getElementById('alert-card-view');
            if (!tableView || !cardView) {
                console.error('The selected alert layout is unavailable.');
                return;
            }
            tableView.hidden = showCards;
            cardView.hidden = !showCards;
            document.querySelectorAll('[data-alert-view]').forEach((button) => {
                button.setAttribute(
                    'aria-pressed',
                    String(button.dataset.alertView === toggle.dataset.alertView),
                );
            });
            refreshAlertSelectionControls();
        });
    });

    const alertSelectionToggle = document.querySelector('[data-alert-select-all]');
    const alertCheckboxes = Array.from(document.querySelectorAll('[data-alert-checkbox]'));
    const alertTableView = document.getElementById('alert-table-view');
    const alertCardView = document.getElementById('alert-card-view');
    const alertBulkButtons = document.querySelectorAll('[data-alert-bulk-button]');

    function activeAlertView() {
        if (alertCardView && !alertCardView.hidden) return alertCardView;
        return alertTableView;
    }

    function refreshAlertSelectionControls() {
        if (!alertTableView || !alertCardView) return;
        const activeView = activeAlertView();
        alertCheckboxes.forEach((checkbox) => {
            checkbox.disabled = !activeView?.contains(checkbox);
        });
        const available = alertCheckboxes.filter(
            (checkbox) => !checkbox.disabled,
        );
        const selected = available.filter((checkbox) => checkbox.checked).length;
        alertBulkButtons.forEach((button) => {
            const disabled = available.length === 0 || selected === 0;
            button.disabled = disabled;
            button.setAttribute('aria-disabled', String(disabled));
        });
        if (alertSelectionToggle) {
            alertSelectionToggle.checked = available.length > 0 && selected === available.length;
            alertSelectionToggle.indeterminate = selected > 0 && selected < available.length;
        }
    }

    alertCheckboxes.forEach((checkbox) => {
        checkbox.addEventListener('change', () => {
            alertCheckboxes.forEach((peer) => {
                if (peer.dataset.alertId === checkbox.dataset.alertId) {
                    peer.checked = checkbox.checked;
                }
            });
            refreshAlertSelectionControls();
        });
    });

    alertSelectionToggle?.addEventListener('change', () => {
        const activeView = activeAlertView();
        alertCheckboxes.forEach((checkbox) => {
            if (activeView?.contains(checkbox) && !checkbox.disabled) {
                alertCheckboxes.forEach((peer) => {
                    if (peer.dataset.alertId === checkbox.dataset.alertId) {
                        peer.checked = alertSelectionToggle.checked;
                    }
                });
            }
        });
        refreshAlertSelectionControls();
    });
    refreshAlertSelectionControls();

    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Tab' || !activeDrawer) return;
        const focusable = Array.from(activeDrawer.querySelectorAll(
            'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        )).filter((element) => element.offsetParent !== null);
        if (!focusable.length) {
            event.preventDefault();
            activeDrawer.focus();
            return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    });

    document.querySelectorAll('table').forEach((table) => {
        const body = table.tBodies[0];
        if (!body) return;

        const headers = Array.from(table.querySelectorAll('thead th')).map((header) => header.textContent.trim());
        Array.from(body.rows).forEach((row) => {
            Array.from(row.cells).forEach((cell, columnIndex) => {
                if (!cell.hasAttribute('colspan') && headers[columnIndex]) {
                    cell.dataset.label = headers[columnIndex];
                }
            });
        });
        if (table.hasAttribute('data-sort-disabled')) return;
        table.querySelectorAll('thead th').forEach((header, columnIndex) => {
            const label = headers[columnIndex];
            if (!label) return;

            const sortButton = document.createElement('button');
            sortButton.type = 'button';
            sortButton.className = 'table-sort';
            sortButton.textContent = label;
            sortButton.setAttribute('aria-label', `Sort by ${label}`);
            header.replaceChildren(sortButton);

            sortButton.addEventListener('click', () => {
                const direction = header.getAttribute('aria-sort') === 'ascending'
                    ? 'descending'
                    : 'ascending';
                table.querySelectorAll('thead th').forEach((item) => {
                    item.removeAttribute('aria-sort');
                });

                const rows = Array.from(body.rows);
                rows.sort((left, right) => {
                    const leftText = left.cells[columnIndex]?.textContent.trim() ?? '';
                    const rightText = right.cells[columnIndex]?.textContent.trim() ?? '';
                    const leftNumber = Number(leftText.replace(/[,%\s]/g, ''));
                    const rightNumber = Number(rightText.replace(/[,%\s]/g, ''));
                    const bothNumeric = leftText !== '' && rightText !== ''
                        && Number.isFinite(leftNumber) && Number.isFinite(rightNumber);
                    const comparison = bothNumeric
                        ? leftNumber - rightNumber
                        : leftText.localeCompare(rightText, undefined, { numeric: true, sensitivity: 'base' });
                    return direction === 'ascending' ? comparison : -comparison;
                });
                rows.forEach((row) => body.append(row));
                header.setAttribute('aria-sort', direction);
                table.dispatchEvent(new Event('table:sorted'));
            });
        });
    });

    const chartCanvases = document.querySelectorAll('canvas[data-chart-source]');
    if (chartCanvases.length && typeof window.Chart !== 'function') {
        console.error('Charts could not be loaded; use the corresponding data tables instead.');
    } else {
        const mentorPortal = root.dataset.role === 'mentor';
        if (mentorPortal) {
            window.Chart.defaults.font.size = Math.max(13, window.Chart.defaults.font.size);
        }
        const chartStyles = window.getComputedStyle(root);
        const chartColors = {
            primary: chartStyles.getPropertyValue('--color-primary').trim(),
            low: chartStyles.getPropertyValue('--color-low').trim(),
            watch: chartStyles.getPropertyValue('--color-watch').trim(),
            elevated: chartStyles.getPropertyValue('--color-elevated').trim(),
            high: chartStyles.getPropertyValue('--color-high').trim(),
            info: chartStyles.getPropertyValue('--color-info').trim(),
            border: chartStyles.getPropertyValue('--color-border').trim(),
            text: chartStyles.getPropertyValue('--color-text-muted').trim(),
        };
        chartCanvases.forEach((canvas) => {
            const payload = document.getElementById(canvas.dataset.chartSource);
            if (!payload) {
                console.error('Chart data is unavailable.');
                return;
            }
            try {
                const config = JSON.parse(payload.textContent);
                const datasets = config.datasets.map((dataset) => {
                    const colors = dataset.colors?.map((color) => chartColors[color] ?? chartColors.primary);
                    return {
                        ...dataset,
                        borderColor: colors ?? chartColors[dataset.color] ?? chartColors.primary,
                        backgroundColor: colors ?? chartColors[dataset.color] ?? chartColors.primary,
                        borderWidth: 2,
                        tension: 0.25,
                    };
                });
                const options = {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { position: 'bottom', labels: { color: chartColors.text } },
                        tooltip: {
                            callbacks: {
                                label(context) {
                                    const label = config.type === 'doughnut'
                                        ? context.label
                                        : (context.dataset.label || context.label || '');
                                    return `${label}: ${context.formattedValue}${config.tooltipSuffix ?? ''}`;
                                },
                            },
                        },
                    },
                };
                if (config.stacked) {
                    options.scales = {
                        x: {
                            stacked: true,
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
                            title: {
                                display: Boolean(config.xAxisTitle),
                                text: config.xAxisTitle,
                                color: chartColors.text,
                            },
                        },
                        y: {
                            stacked: true,
                            beginAtZero: true,
                            ticks: { color: chartColors.text, precision: config.integerAxis ? 0 : undefined },
                            grid: { color: chartColors.border },
                            title: {
                                display: Boolean(config.yAxisTitle),
                                text: config.yAxisTitle,
                                color: chartColors.text,
                            },
                        },
                    };
                } else if (config.type !== 'doughnut') {
                    options.scales = {
                        x: {
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
                            title: {
                                display: Boolean(config.xAxisTitle),
                                text: config.xAxisTitle,
                                color: chartColors.text,
                            },
                        },
                        y: {
                            beginAtZero: true,
                            ticks: { color: chartColors.text, precision: config.integerAxis ? 0 : undefined },
                            grid: { color: chartColors.border },
                            title: {
                                display: Boolean(config.yAxisTitle),
                                text: config.yAxisTitle,
                                color: chartColors.text,
                            },
                        },
                    };
                }
                new window.Chart(canvas, {
                    type: config.type,
                    data: { labels: config.labels, datasets },
                    options,
                });
            } catch (error) {
                console.error('Chart data could not be rendered.', error);
            }
        });
    }

    const menteeSearch = document.querySelector('[data-mentor-search]');
    const menteeRiskFilter = document.querySelector('[data-mentor-risk-filter]');
    const menteeTrendFilter = document.querySelector('[data-mentor-trend-filter]');
    const menteeSort = document.querySelector('[data-mentor-sort]');
    const menteeTable = document.querySelector('.mentor-table');
    if (menteeSearch && menteeRiskFilter && menteeTrendFilter && menteeTable) {
        const menteeBody = menteeTable.tBodies[0];
        const noMenteeResults = document.querySelector('[data-mentor-no-results]');
        const noAssignedMentees = menteeBody?.querySelector('[data-mentor-empty-row]');
        const pageInfo = document.querySelector('[data-mentor-page-info]');
        const pageControls = document.querySelector('[data-mentor-page-controls]');
        const pageNumber = document.querySelector('[data-mentor-page-number]');
        const previousPage = document.querySelector('[data-mentor-page-previous]');
        const nextPage = document.querySelector('[data-mentor-page-next]');
        const pageSize = 8;
        let currentPage = 1;
        if (!menteeBody || !pageInfo || !pageControls || !pageNumber || !previousPage || !nextPage) return;

        const filterMentees = () => {
            const query = menteeSearch.value.trim().toLocaleLowerCase();
            const matchingRows = Array.from(menteeBody.querySelectorAll('[data-mentor-row]')).filter((row) => (
                row.dataset.search.includes(query)
                && (menteeRiskFilter.value === 'all' || row.dataset.risk === menteeRiskFilter.value)
                && (menteeTrendFilter.value === 'all' || row.dataset.trend === menteeTrendFilter.value)
            ));
            const totalRows = menteeBody.querySelectorAll('[data-mentor-row]').length;
            const pageCount = Math.max(1, Math.ceil(matchingRows.length / pageSize));
            currentPage = Math.min(currentPage, pageCount);
            const firstRow = (currentPage - 1) * pageSize;
            const visibleRows = new Set(matchingRows.slice(firstRow, firstRow + pageSize));
            Array.from(menteeBody.querySelectorAll('[data-mentor-row]')).forEach((row) => {
                row.hidden = !visibleRows.has(row);
            });
            if (noAssignedMentees) noAssignedMentees.hidden = totalRows > 0;
            if (noMenteeResults) noMenteeResults.hidden = totalRows === 0 || matchingRows.length > 0;
            pageControls.hidden = matchingRows.length <= pageSize;
            pageInfo.textContent = matchingRows.length
                ? `Showing ${firstRow + 1}–${Math.min(firstRow + pageSize, matchingRows.length)} of ${matchingRows.length} mentees`
                : 'Showing 0 mentees';
            pageNumber.textContent = `Page ${currentPage} of ${pageCount}`;
            previousPage.disabled = currentPage <= 1;
            nextPage.disabled = currentPage >= pageCount;
        };
        const resetAndFilter = () => {
            currentPage = 1;
            filterMentees();
        };
        menteeSearch.addEventListener('input', resetAndFilter);
        menteeRiskFilter.addEventListener('change', resetAndFilter);
        menteeTrendFilter.addEventListener('change', resetAndFilter);
        menteeSort?.addEventListener('change', () => {
            if (!menteeSort.value) return;
            const [columnIndexValue, direction] = menteeSort.value.split(':');
            const sortButton = menteeTable.querySelectorAll('thead th .table-sort')[Number(columnIndexValue)];
            const header = sortButton?.closest('th');
            if (!sortButton || !header) {
                console.error('The selected mentee sort is unavailable.');
                menteeSort.value = '';
                return;
            }
            const currentDirection = header.getAttribute('aria-sort');
            if (direction === 'descending' && !currentDirection) {
                sortButton.click();
                sortButton.click();
            } else if (currentDirection !== direction) {
                sortButton.click();
            } else {
                resetAndFilter();
            }
            menteeSort.value = '';
        });
        previousPage.addEventListener('click', () => {
            currentPage = Math.max(1, currentPage - 1);
            filterMentees();
        });
        nextPage.addEventListener('click', () => {
            currentPage += 1;
            filterMentees();
        });
        menteeTable.addEventListener('table:sorted', resetAndFilter);
        filterMentees();
    }

    document.querySelectorAll('[data-row-href]').forEach((row) => {
        const navigateToRow = () => {
            if (row.dataset.rowHref) window.location.assign(row.dataset.rowHref);
        };
        row.addEventListener('click', (event) => {
            if (event.target instanceof Element && event.target.closest('a, button, input, select, textarea')) return;
            navigateToRow();
        });
        row.addEventListener('keydown', (event) => {
            if (event.target !== row || (event.key !== 'Enter' && event.key !== ' ')) return;
            event.preventDefault();
            navigateToRow();
        });
    });

    const mentorActionDialog = document.getElementById('mentor-action-confirm');
    const mentorActionDialogMessage = mentorActionDialog?.querySelector('[data-mentor-confirm-message]');
    const mentorActionDialogSubmit = mentorActionDialog?.querySelector('[data-mentor-confirm-submit]');
    let pendingMentorActionForm = null;
    let pendingMentorActionSubmitter = null;
    let mentorActionDialogOpener = null;

    document.querySelectorAll('form[data-mentor-confirm]').forEach((form) => {
        form.addEventListener('submit', (event) => {
            if (form.dataset.confirmConfirmed === 'true') {
                return;
            }
            event.preventDefault();
            if (
                !(mentorActionDialog instanceof HTMLDialogElement)
                || !(mentorActionDialogMessage instanceof HTMLElement)
                || !(mentorActionDialogSubmit instanceof HTMLButtonElement)
            ) {
                console.error('The mentor action confirmation dialog is unavailable.');
                return;
            }
            pendingMentorActionForm = form;
            pendingMentorActionSubmitter = event.submitter;
            mentorActionDialogOpener = event.submitter instanceof HTMLElement ? event.submitter : form;
            mentorActionDialogMessage.textContent = form.dataset.mentorConfirm;
            mentorActionDialogSubmit.textContent = event.submitter?.textContent?.trim() || 'Continue';
            if (!mentorActionDialog.open) mentorActionDialog.showModal();
            mentorActionDialogSubmit.focus();
        });
    });

    if (mentorActionDialog instanceof HTMLDialogElement) {
        mentorActionDialog.addEventListener('close', () => {
            if (mentorActionDialogOpener?.isConnected) mentorActionDialogOpener.focus();
            mentorActionDialogOpener = null;
            pendingMentorActionForm = null;
            pendingMentorActionSubmitter = null;
            if (mentorActionDialogSubmit instanceof HTMLButtonElement) {
                mentorActionDialogSubmit.textContent = 'Continue';
            }
        });
    }

    mentorActionDialogSubmit?.addEventListener('click', () => {
        const form = pendingMentorActionForm;
        const submitter = pendingMentorActionSubmitter;
        if (!(form instanceof HTMLFormElement) || !(mentorActionDialog instanceof HTMLDialogElement)) return;
        form.dataset.confirmConfirmed = 'true';
        mentorActionDialog.close();
        form.requestSubmit(submitter || undefined);
    });

    document.querySelectorAll('form[method="post"]').forEach((form) => {
        form.addEventListener('submit', (event) => {
            if (form.dataset.confirmConfirmed === 'true') {
                delete form.dataset.confirmConfirmed;
            } else if (form.hasAttribute('data-mentor-confirm')) {
                return;
            }
            const confirmation = event.submitter?.dataset.confirm;
            if (confirmation && !window.confirm(confirmation)) {
                event.preventDefault();
                return;
            }
            if (form.dataset.submitting === 'true') {
                event.preventDefault();
                return;
            }

            form.dataset.submitting = 'true';
            form.setAttribute('aria-busy', 'true');
            const status = document.createElement('span');
            status.className = 'sr-only';
            status.setAttribute('role', 'status');
            status.textContent = 'Submitting...';
            form.append(status);
            if (event.submitter) event.submitter.setAttribute('aria-disabled', 'true');
        });
    });
})();
