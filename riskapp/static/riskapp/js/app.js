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
            if (palette?.open) palette.close();
            if (shortcutsDialog?.open) shortcutsDialog.close();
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
        });
    });

    document.querySelectorAll('.chart-card__table-toggle').forEach((toggle) => {
        toggle.addEventListener('click', () => {
            const table = document.getElementById(toggle.getAttribute('aria-controls'));
            if (!table) {
                console.error('The chart data table is unavailable.');
                return;
            }
            const expanded = toggle.getAttribute('aria-expanded') === 'true';
            toggle.setAttribute('aria-expanded', String(!expanded));
            table.hidden = expanded;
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
        });
    });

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
            });
        });
    });

    const chartCanvases = document.querySelectorAll('canvas[data-chart-source]');
    if (chartCanvases.length && typeof window.Chart !== 'function') {
        console.error('Charts could not be loaded; use the corresponding data tables instead.');
    } else {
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
                    },
                };
                if (config.stacked) {
                    options.scales = {
                        x: {
                            stacked: true,
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
                        },
                        y: {
                            stacked: true,
                            beginAtZero: true,
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
                        },
                    };
                } else if (config.type !== 'doughnut') {
                    options.scales = {
                        x: {
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
                        },
                        y: {
                            beginAtZero: true,
                            ticks: { color: chartColors.text },
                            grid: { color: chartColors.border },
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
    if (menteeSearch && menteeRiskFilter && menteeTrendFilter) {
        const menteeRows = Array.from(document.querySelectorAll('[data-mentor-row]'));
        const noMenteeResults = document.querySelector('[data-mentor-no-results]');
        const filterMentees = () => {
            const query = menteeSearch.value.trim().toLocaleLowerCase();
            let visible = 0;
            menteeRows.forEach((row) => {
                const matches = row.dataset.search.includes(query)
                    && (menteeRiskFilter.value === 'all' || row.dataset.risk === menteeRiskFilter.value)
                    && (menteeTrendFilter.value === 'all' || row.dataset.trend === menteeTrendFilter.value);
                row.hidden = !matches;
                if (matches) visible += 1;
            });
            if (noMenteeResults) noMenteeResults.hidden = visible > 0;
        };
        menteeSearch.addEventListener('input', filterMentees);
        menteeRiskFilter.addEventListener('change', filterMentees);
        menteeTrendFilter.addEventListener('change', filterMentees);
    }

    document.querySelectorAll('form[method="post"]').forEach((form) => {
        form.addEventListener('submit', (event) => {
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
