// Kittyhack - UI helpers extracted from src/server.py inline scripts
// Served from www/ via app.py static_assets mapping.

(function () {
    "use strict";

    function q(sel, root) {
        try { return (root || document).querySelector(sel); } catch (e) { return null; }
    }

    function qa(sel, root) {
        try { return Array.from((root || document).querySelectorAll(sel)); } catch (e) { return []; }
    }

    function closest(el, sel) {
        try { return el && el.closest ? el.closest(sel) : null; } catch (e) { return null; }
    }

    function onceFlag(obj, key) {
        try {
            if (!obj) return false;
            if (obj[key]) return false;
            obj[key] = true;
            return true;
        } catch (e) {
            return true;
        }
    }

    function initTooltipWrappers(scope) {
        // For event tables rendered as raw HTML: .tooltip-wrapper[title]
        // Initialize Bootstrap tooltips without requiring jQuery.
        if (!(window.bootstrap && window.bootstrap.Tooltip)) return;
        var root = scope || document;
        var els = qa('.tooltip-wrapper[title]', root);
        els.forEach(function (el) {
            try {
                if (el.getAttribute('data-kh-tooltip-init') === '1') return;
                // Bootstrap expects either title attribute or data-bs-title.
                window.bootstrap.Tooltip.getOrCreateInstance(el);
                el.setAttribute('data-kh-tooltip-init', '1');
            } catch (e) {
                // ignore per element
            }
        });
    }

    function initCollapseAriaExpanded() {
        if (!onceFlag(window, '__khCollapseAriaExpanded')) return;
        // Keep aria-expanded in sync for buttons that control collapse targets.
        document.addEventListener('shown.bs.collapse', function (e) {
            try {
                var btn = document.querySelector('[data-bs-target="#' + e.target.id + '"]');
                if (btn) btn.setAttribute('aria-expanded', 'true');
            } catch (err) {}
        });
        document.addEventListener('hidden.bs.collapse', function (e) {
            try {
                var btn = document.querySelector('[data-bs-target="#' + e.target.id + '"]');
                if (btn) btn.setAttribute('aria-expanded', 'false');
            } catch (err) {}
        });
    }

    function initUnsavedChangesHighlighter(opts) {
        // Generic unsaved-change highlighter using event delegation.
        // opts: { containerId, saveButtonId, initDelayMs, sliderSelector }
        var container = q('#' + (opts.containerId || ''));
        var saveBtn = q('#' + (opts.saveButtonId || ''));
        if (!container || !saveBtn) return;

        if (container.getAttribute('data-kh-unsaved-init') === '1') return;
        container.setAttribute('data-kh-unsaved-init', '1');

        var isInitializing = true;
        var initDelay = (typeof opts.initDelayMs === 'number') ? opts.initDelayMs : 1000;
        setTimeout(function () { isInitializing = false; }, initDelay);

        function markUnsaved(el) {
            if (isInitializing) return;
            try { el.classList.add('unsaved-input'); } catch (e) {}
            try { saveBtn.classList.add('save-button-highlight'); } catch (e) {}
        }

        function markSliderUnsaved(inputEl) {
            if (isInitializing) return;
            if (!inputEl || !inputEl.id) return;
            var group = closest(inputEl, '.form-group') || closest(inputEl, '.shiny-input-container') || inputEl.parentElement;
            if (!group) return;
            // Ion.RangeSlider markup uses these classes.
            qa('.irs-single, .irs-bar, .irs-handle', group).forEach(function (n) {
                try { n.classList.add('unsaved-input'); } catch (e) {}
            });
            try { saveBtn.classList.add('save-button-highlight'); } catch (e) {}
        }

        // Input/change delegation
        container.addEventListener('change', function (ev) {
            var t = ev.target;
            if (!t || closest(t, '.kh-no-unsaved')) return;
            // Range slider hidden input
            if (t.matches && t.matches(opts.sliderSelector || 'input.js-range-slider')) {
                markSliderUnsaved(t);
                return;
            }
            if (t.matches && (t.matches('input') || t.matches('select') || t.matches('textarea'))) {
                markUnsaved(t);
            }
        }, true);

        container.addEventListener('input', function (ev) {
            var t = ev.target;
            if (!t || closest(t, '.kh-no-unsaved')) return;
            if (t.matches && t.matches(opts.sliderSelector || 'input.js-range-slider')) {
                markSliderUnsaved(t);
                return;
            }
            if (t.matches && (t.matches('input[type="text"]') || t.matches('input[type="password"]') || t.matches('textarea'))) {
                markUnsaved(t);
            }
        }, true);

        // Also detect slider drag end (mousedown/touchstart on handle -> one-shot mouseup/touchend)
        function handleSliderDragStart(ev) {
            var handle = closest(ev.target, '.irs-handle');
            if (!handle) return;
            var group = closest(handle, '.form-group') || closest(handle, '.shiny-input-container') || handle.parentElement;
            var sliderInput = group ? q('input.js-range-slider', group) : null;
            if (!sliderInput) return;
            var done = false;
            function onUp() {
                if (done) return;
                done = true;
                markSliderUnsaved(sliderInput);
                document.removeEventListener('mouseup', onUp, true);
                document.removeEventListener('touchend', onUp, true);
            }
            document.addEventListener('mouseup', onUp, true);
            document.addEventListener('touchend', onUp, true);
        }
        container.addEventListener('mousedown', handleSliderDragStart, true);
        container.addEventListener('touchstart', handleSliderDragStart, true);

        // Reset on save click
        saveBtn.addEventListener('click', function () {
            try {
                qa('.unsaved-input', container).forEach(function (n) { n.classList.remove('unsaved-input'); });
                saveBtn.classList.remove('save-button-highlight');
            } catch (e) {}
        }, true);
    }

    function configHasUnsavedChanges() {
        var container = q('#config_tab_container');
        var saveBtn = q('#bSaveKittyhackConfig');
        if (!container || !saveBtn) return false;
        if (saveBtn.classList.contains('save-button-highlight')) return true;
        return !!q('.unsaved-input', container);
    }

    function initConfigTabLeaveConfirm() {
        if (!onceFlag(window, '__khConfigTabLeaveConfirm')) return;
        // Bootstrap already starts the tab change on click before a nested
        // window.confirm() returns, so Cancel cannot stop a click handler.
        // show.bs.tab is cancelable and fires before the pane switches.
        var allowingTabChange = false;
        document.addEventListener('show.bs.tab', function (ev) {
            var link = ev.target;
            if (!link || !link.getAttribute) return;
            var dest = link.getAttribute('data-value');
            if (dest === 'configuration') return;
            var from = ev.relatedTarget;
            var fromVal = (from && from.getAttribute) ? from.getAttribute('data-value') : '';
            if (fromVal && fromVal !== 'configuration') return;
            if (allowingTabChange) {
                allowingTabChange = false;
                return;
            }
            if (!configHasUnsavedChanges()) return;

            ev.preventDefault();

            var msgEl = q('#kh_config_leave_i18n');
            var msg = (msgEl && msgEl.getAttribute('data-msg')) ||
                'Your settings have unsaved changes. Leave without saving?';
            if (!window.confirm(msg)) return;

            allowingTabChange = true;
            try {
                if (window.bootstrap && window.bootstrap.Tab) {
                    window.bootstrap.Tab.getOrCreateInstance(link).show();
                } else {
                    link.click();
                }
            } catch (err) {
                allowingTabChange = false;
            }
        });
    }

    function initIpCameraUrlToggle() {
        // Toggle IP camera specific inputs visibility based on #camera_source
        // Expects containers: #ip_camera_url_container, #ip_camera_warning, #ip_camera_pipeline_settings
        var sel = q('#camera_source');
        var urlWrap = q('#ip_camera_url_container');
        var warn = q('#ip_camera_warning');
        var pipelineWrap = q('#ip_camera_pipeline_settings');
        if (!sel || (!urlWrap && !warn && !pipelineWrap)) return;

        if (sel.getAttribute('data-kh-ipcam-bound') === '1') return;
        sel.setAttribute('data-kh-ipcam-bound', '1');

        function apply() {
            var isIp = false;
            try { isIp = (String(sel.value) === 'ip_camera'); } catch (e) {}
            if (urlWrap) urlWrap.style.display = isIp ? '' : 'none';
            if (warn) warn.style.display = isIp ? '' : 'none';
            if (pipelineWrap) pipelineWrap.style.display = isIp ? '' : 'none';
        }

        apply();
        sel.addEventListener('change', apply, true);
    }

    function initUpdateRepoToggle() {
        // Toggle custom repository input / help texts / beta warning
        // based on #update_repository_mode.
        // Expects: #update_repository_container, #update_repository_help,
        //          #update_repository_custom_help, #update_repository_beta_warning
        var sel = q('#update_repository_mode');
        var urlWrap = q('#update_repository_container');
        var helpWrap = q('#update_repository_help');
        var customHelpWrap = q('#update_repository_custom_help');
        var betaWarn = q('#update_repository_beta_warning');
        if (!sel || (!urlWrap && !helpWrap && !customHelpWrap && !betaWarn)) return;

        if (sel.getAttribute('data-kh-updaterepo-bound') === '1') return;
        sel.setAttribute('data-kh-updaterepo-bound', '1');

        function apply() {
            var mode = '';
            try { mode = String(sel.value || ''); } catch (e) {}
            var isCustom = (mode === 'custom');
            var isBeta = (mode === 'beta');
            var isStandard = (mode === 'standard');
            if (urlWrap) urlWrap.style.display = isCustom ? '' : 'none';
            if (helpWrap) helpWrap.style.display = isStandard ? '' : 'none';
            // owner/repo format details only when Custom is selected.
            if (customHelpWrap) customHelpWrap.style.display = isCustom ? '' : 'none';
            if (betaWarn) betaWarn.style.display = isBeta ? '' : 'none';
        }

        apply();
        sel.addEventListener('change', apply, true);
    }

    function initModelServerToggle() {
        // Show the public-server note, custom host/port, and the name/email
        // fields that match #model_server_mode. Name and email are public only.
        var sel = q('#model_server_mode');
        if (!sel) return;
        if (sel.getAttribute('data-kh-modelserver-bound') === '1') return;
        sel.setAttribute('data-kh-modelserver-bound', '1');

        function apply() {
            var mode = '';
            try { mode = String(sel.value || ''); } catch (e) {}
            var publicNote = q('#model_server_public_note');
            var customFields = q('#model_server_custom_fields');
            var identity = q('#model_server_identity');
            if (publicNote) publicNote.style.display = mode === 'public' ? '' : 'none';
            if (customFields) customFields.style.display = mode === 'custom' ? '' : 'none';
            if (identity) identity.style.display = mode === 'public' ? '' : 'none';
        }

        apply();
        sel.addEventListener('change', apply, true);
    }

    function initOriginalModelWarning() {
        // Show the v1/v2 warning only while an original Kittyflap model is selected.
        var sel = q('#selectedModel');
        var warn = q('#original_model_warning');
        if (!sel || !warn) return;
        if (sel.getAttribute('data-kh-modelwarn-bound') === '1') return;
        sel.setAttribute('data-kh-modelwarn-bound', '1');

        function apply() {
            var value = '';
            try { value = String(sel.value || ''); } catch (e) {}
            warn.style.display = value.indexOf('tflite::') === 0 ? '' : 'none';
        }

        apply();
        sel.addEventListener('change', apply, true);
    }

    function initRequirePirForCameraEntryToggle() {
        // The outside-PIR switch only applies when camera cat detection or
        // camera motion detection is on. Keep it visible, but disabled otherwise.
        var catSw = q('#btnUseCameraForCatDetection');
        var motionSw = q('#btnUseCameraForMotionDetection');
        var wrap = q('#require_pir_for_camera_entry_container');
        if (!wrap || (!catSw && !motionSw)) return;

        if (wrap.getAttribute('data-kh-pir2fa-bound') === '1') return;
        wrap.setAttribute('data-kh-pir2fa-bound', '1');

        function isOn(el) {
            if (!el) return false;
            try {
                if (el.type === 'checkbox') return !!el.checked;
                return el.classList.contains('active') || el.getAttribute('aria-checked') === 'true';
            } catch (e) {
                return false;
            }
        }

        function apply() {
            var cameraOn = isOn(catSw) || isOn(motionSw);
            var sw = q('#btnRequireOutsidePirForCameraEntry');
            var hint = q('#require_pir_for_camera_entry_disabled_hint');
            if (sw) sw.disabled = !cameraOn;
            wrap.classList.toggle('kh-control-disabled', !cameraOn);
            if (hint) hint.style.display = cameraOn ? 'none' : '';
            var pauseWrap = q('#camera_unlock_miss_pause_container');
            if (pauseWrap) {
                pauseWrap.classList.toggle('kh-control-disabled', !cameraOn);
                ['#btnCameraUnlockMissPause', '#numCameraUnlockMissCount', '#numCameraUnlockMissPauseMinutes'].forEach(function (sel) {
                    var el = q(sel);
                    if (el) el.disabled = !cameraOn;
                });
            }
        }

        apply();
        if (catSw) {
            catSw.addEventListener('change', apply, true);
            catSw.addEventListener('click', apply, true);
        }
        if (motionSw) {
            motionSw.addEventListener('change', apply, true);
            motionSw.addEventListener('click', apply, true);
        }
    }

    function initLogicToggles() {
        // Handles "Show decision logic" blocks for entry and exit.
        if (!onceFlag(window, '__khLogicToggleGlobal')) return;

        function toggleSection(btnId, sectionId, hintId) {
            var btn = document.getElementById(btnId);
            var section = document.getElementById(sectionId);
            var hint = hintId ? document.getElementById(hintId) : null;
            if (!btn || !section) return;
            var span = btn.querySelector('span');
            var showLbl = btn.getAttribute('data-show-label') || '';
            var hideLbl = btn.getAttribute('data-hide-label') || '';
            var isHidden = (section.style.display === 'none' || section.style.display === '');
            section.style.display = isHidden ? 'block' : 'none';
            if (hint) hint.style.display = isHidden ? 'block' : 'none';
            if (span) span.textContent = isHidden ? hideLbl : showLbl;
        }

        function showLogic(containerId, mode) {
            var container = document.getElementById(containerId);
            if (!container) return;
            qa('.kh-flow', container).forEach(function (el) {
                try {
                    el.style.display = (el.getAttribute('data-mode') === mode) ? 'block' : 'none';
                } catch (e) {}
            });
        }

        document.addEventListener('click', function (e) {
            var t = e.target;
            if (!t) return;

            if (t.id === 'btn_toggle_entry_logic' || closest(t, '#btn_toggle_entry_logic')) {
                toggleSection('btn_toggle_entry_logic', 'entry_logic_expand', 'entry_logic_hint');
                var sel = document.getElementById('txtAllowedToEnter');
                if (sel) showLogic('entry_logic_flows', sel.value);
            }

            if (t.id === 'btn_toggle_exit_logic' || closest(t, '#btn_toggle_exit_logic')) {
                toggleSection('btn_toggle_exit_logic', 'exit_logic_expand', 'exit_logic_hint');
                var sel2 = document.getElementById('btnAllowedToExit');
                if (sel2) showLogic('exit_logic_flows', sel2.value);
            }

            if (t.id === 'btn_toggle_remote_diagrams' || closest(t, '#btn_toggle_remote_diagrams')) {
                toggleSection('btn_toggle_remote_diagrams', 'remote_diagrams_expand', '');
            }
        }, true);

        document.addEventListener('change', function (e) {
            var t = e.target;
            if (!t) return;
            if (t.id === 'txtAllowedToEnter') {
                showLogic('entry_logic_flows', t.value);
            }
            if (t.id === 'btnAllowedToExit') {
                showLogic('exit_logic_flows', t.value);
            }
        }, true);
    }

    function initManageCatsRFIDValidation() {
        // Validates all inputs with id prefix mng_cat_rfid_ and writes status into mng_cat_rfid_status_<id>
        var container = q('#manage_cats_container');
        if (!container) return;

        var i18n = q('#kh_manage_cats_i18n');
        var msgEmpty = i18n ? (i18n.getAttribute('data-msg-empty') || '') : '';
        var msgValid = i18n ? (i18n.getAttribute('data-msg-valid') || 'Valid RFID') : 'Valid RFID';
        var msgInvalid = i18n ? (i18n.getAttribute('data-msg-invalid') || 'Invalid RFID') : 'Invalid RFID';

        function validateInput(inp) {
            if (!inp || !inp.id) return;
            var id = String(inp.id).replace('mng_cat_rfid_', '');
            var box = document.getElementById('mng_cat_rfid_status_' + id);
            if (!box) return;

            var raw = (inp.value || '');
            var val = raw.trim();
            var hex = val.toUpperCase();

            if (hex === '') {
                box.textContent = msgEmpty;
                box.className = 'rfid-status rfid-empty';
                return;
            }

            if (hex.length === 16 && /^[0-9A-F]{16}$/.test(hex)) {
                box.textContent = msgValid;
                box.className = 'rfid-status rfid-valid';
            } else {
                box.textContent = msgInvalid;
                box.className = 'rfid-status rfid-invalid';
            }
        }

        // Bind each input once
        qa('input[id^="mng_cat_rfid_"]', container).forEach(function (inp) {
            try {
                if (inp.getAttribute('data-kh-rfid-bound') === '1') return;
                inp.setAttribute('data-kh-rfid-bound', '1');
                ['input', 'change', 'blur'].forEach(function (evt) {
                    inp.addEventListener(evt, function () { validateInput(inp); }, true);
                });
                validateInput(inp);
            } catch (e) {}
        });
    }

    function initUpdateProgressModal() {
        // Keeps progress bar in sync with percent text + animates dots.
        var modal = q('#update_progress_modal');
        if (!modal) return;

        if (modal.getAttribute('data-kh-update-init') === '1') return;
        modal.setAttribute('data-kh-update-init', '1');

        var percentTextEl = q('#progress_percent_text', modal);
        var barEl = q('#progress_bar', modal);
        var msgEl = q('#in_progress_dots', modal);

        function updateBar() {
            if (!percentTextEl || !barEl) return;
            var percent = String(percentTextEl.textContent || '').trim();
            if (percent.endsWith('%')) percent = percent.slice(0, -1);
            var val = parseInt(percent, 10);
            if (!isNaN(val)) barEl.style.width = val + '%';
        }

        try {
            if (window.MutationObserver && percentTextEl) {
                var observer = new MutationObserver(updateBar);
                observer.observe(percentTextEl, { childList: true, subtree: true });
                updateBar();
            } else {
                updateBar();
            }
        } catch (e) {
            updateBar();
        }

        // Dots animation; stop when modal is removed
        var dots = 0;
        var intervalId = setInterval(function () {
            if (!document.body.contains(modal)) {
                clearInterval(intervalId);
                return;
            }
            if (msgEl) {
                dots = (dots + 1) % 4;
                msgEl.textContent = '.'.repeat(dots);
            }
        }, 700);
    }

    function initInfoPopovers() {
        // Close an open setting explanation when tapping elsewhere, including on phones.
        if (!onceFlag(window, '__khInfoPopoverGlobal')) return;

        function hidePopover(pop) {
            try {
                var id = pop.getAttribute('id');
                var trigger = id ? document.querySelector('[aria-describedby="' + id + '"]') : null;
                if (trigger && window.bootstrap && window.bootstrap.Popover) {
                    var inst = window.bootstrap.Popover.getInstance(trigger);
                    if (inst) {
                        inst.hide();
                        return;
                    }
                }
            } catch (e) {}
            try { pop.classList.remove('show'); } catch (e2) {}
        }

        document.addEventListener('click', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            if (t.closest('.popover.kh-info-popover')) return;
            var btn = t.closest('.kh-info-btn');
            if (btn) {
                // Let the icon toggle its own popover. Close any other one afterwards.
                setTimeout(function () {
                    qa('.popover.kh-info-popover.show').forEach(function (pop) {
                        var id = pop.getAttribute('id');
                        var trigger = id ? document.querySelector('[aria-describedby="' + id + '"]') : null;
                        if (trigger && (trigger === btn || trigger.contains(btn) || btn.contains(trigger))) return;
                        hidePopover(pop);
                    });
                }, 0);
                return;
            }
            qa('.popover.kh-info-popover.show').forEach(hidePopover);
        }, true);

        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            qa('.popover.kh-info-popover.show').forEach(hidePopover);
        });
    }

    function initReleaseNotesFold() {
        qa('.release-notes-fold').forEach(function (fold) {
            if (fold.getAttribute('data-kh-fold-init') === '1') return;
            var notes = q('.release_notes', fold);
            var btn = q('.release-notes-fold-toggle', fold);
            if (!notes || !btn) return;
            fold.setAttribute('data-kh-fold-init', '1');

            btn.addEventListener('click', function () {
                var expanded = fold.classList.toggle('is-expanded');
                btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                var more = btn.getAttribute('data-label-more') || 'Show more';
                var less = btn.getAttribute('data-label-less') || 'Show less';
                btn.textContent = expanded ? less : more;
            });

            requestAnimationFrame(function () {
                if (fold.classList.contains('is-expanded')) return;
                if (notes.scrollHeight <= notes.clientHeight + 8) {
                    fold.classList.add('is-short');
                }
            });
        });
    }

    function initEventSubjectModeToggle() {
        // One listener for both copies of the button. A rebuilt button keeps
        // the same class, so the click still reaches Shiny after the label changes.
        if (!onceFlag(window, '__khEventSubjectModeToggle')) return;
        document.addEventListener('click', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            var btn = t.closest('.kh-event-subject-btn');
            if (!btn) return;
            if (!(window.Shiny && typeof window.Shiny.setInputValue === 'function')) return;
            window.Shiny.setInputValue('event_subject_mode_clicked', Date.now(), { priority: 'event' });
        });
    }

    function initAll(scope) {
        initCollapseAriaExpanded();
        initEventSubjectModeToggle();
        initTooltipWrappers(scope);
        initInfoPopovers();
        // These run opportunistically when the corresponding UI is present.
        initIpCameraUrlToggle();
        initUpdateRepoToggle();
        initModelServerToggle();
        initOriginalModelWarning();
        initRequirePirForCameraEntryToggle();
        initLogicToggles();
        initManageCatsRFIDValidation();
        initUpdateProgressModal();
        initReleaseNotesFold();

        // Unsaved change markers
        initUnsavedChangesHighlighter({ containerId: 'config_tab_container', saveButtonId: 'bSaveKittyhackConfig', initDelayMs: 1000, sliderSelector: 'input.js-range-slider' });
        initUnsavedChangesHighlighter({ containerId: 'manage_cats_container', saveButtonId: 'mng_cat_save_changes', initDelayMs: 800 });
        initConfigTabLeaveConfirm();
    }

    function installMutationInit() {
        if (!onceFlag(window, '__khServerUiMutationInit')) return;
        // Run once after DOM ready, and again when Shiny re-renders outputs.
        function run() { try { initAll(document); } catch (e) {} }

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', run, { once: true });
        } else {
            setTimeout(run, 0);
        }

        try {
            var scheduled = false;
            var obs = new MutationObserver(function () {
                if (scheduled) return;
                scheduled = true;
                setTimeout(function () {
                    scheduled = false;
                    run();
                }, 0);
            });
            obs.observe(document.body, { childList: true, subtree: true });
        } catch (e) {
            // ignore
        }
    }

    function escapeHtmlText(value) {
        return String(value || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    function escapeHtmlAttr(value) {
        return escapeHtmlText(value).replace(/"/g, '&quot;');
    }

    function formatLocationElapsed(sinceMs, strip) {
        var sec = Math.max(0, (Date.now() - sinceMs) / 1000);
        if (sec < 60) return strip.getAttribute('data-just-now') || 'Just now';
        var total = Math.round(sec);
        var days = Math.floor(total / 86400);
        var hours = Math.floor((total % 86400) / 3600);
        var minutes = Math.floor((total % 3600) / 60);
        var parts = [];
        if (days) parts.push(String(days) + (strip.getAttribute('data-unit-d') || 'd'));
        if (hours) parts.push(String(hours) + (strip.getAttribute('data-unit-h') || 'h'));
        if (minutes || !parts.length) parts.push(String(minutes) + (strip.getAttribute('data-unit-m') || 'm'));
        return parts.join(' ');
    }

    function tickLocationTimes() {
        qa('.kh-cat-loc-time[data-since]').forEach(function (el) {
            var strip = el.closest('.kh-cat-loc-strip');
            var since = Number(el.getAttribute('data-since'));
            if (!strip || !since) return;
            el.textContent = formatLocationElapsed(since, strip);
        });
    }

    function paintLocationChip(chip, direction) {
        var strip = chip.closest('.kh-cat-loc-strip');
        if (!strip || (direction !== 'in' && direction !== 'out')) return;
        var avatar = chip.querySelector('.kh-cat-avatar');
        var catBtn = chip.querySelector('[data-cat-id]');
        var catId = catBtn ? catBtn.getAttribute('data-cat-id') : '';
        var name = avatar ? (avatar.getAttribute('title') || '') : '';
        var label = direction === 'in'
            ? (strip.getAttribute('data-inside') || 'Inside')
            : (strip.getAttribute('data-outside') || 'Outside');
        var next = direction === 'in' ? 'out' : 'in';
        var tone = direction === 'in' ? 'inside' : 'outside';
        var ariaTpl = next === 'in'
            ? (strip.getAttribute('data-aria-in') || '')
            : (strip.getAttribute('data-aria-out') || '');
        var aria = ariaTpl.replace('{name}', name);
        var cycleTpl = strip.querySelector('.kh-cat-loc-cycle-tpl');
        var cycle = cycleTpl ? cycleTpl.innerHTML : '';
        chip.innerHTML =
            (avatar ? avatar.outerHTML : '') +
            '<button type="button" class="kh-cat-loc-btn kh-cat-loc-btn--' + tone + ' is-pressed" ' +
            'data-cat-id="' + escapeHtmlAttr(catId) + '" data-direction="' + next + '" ' +
            'aria-label="' + escapeHtmlAttr(aria) + '">' +
            '<span class="kh-cat-loc-copy">' +
            '<span class="kh-cat-loc-label">' + escapeHtmlText(label) + '</span>' +
            '<span class="kh-cat-loc-time" data-since="' + Date.now() + '">' +
            escapeHtmlText(strip.getAttribute('data-just-now') || 'Just now') +
            '</span></span>' + cycle + '</button>';
    }

    function installCatLocationClicks() {
        if (!onceFlag(window, '__khCatLocationClicks')) return;
        document.addEventListener('pointerdown', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            var btn = t.closest('.kh-cat-loc-btn');
            if (!btn) return;
            btn.classList.add('is-pressed');
        }, true);
        document.addEventListener('pointercancel', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            var btn = t.closest('.kh-cat-loc-btn');
            if (btn) btn.classList.remove('is-pressed');
        }, true);
        document.addEventListener('click', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            var btn = t.closest('.kh-cat-loc-btn');
            if (!btn) return;
            e.preventDefault();
            var catId = btn.getAttribute('data-cat-id');
            var direction = btn.getAttribute('data-direction');
            if (!catId || (direction !== 'in' && direction !== 'out')) return;
            var chip = btn.closest('.kh-cat-loc');
            if (chip) paintLocationChip(chip, direction);
            if (!(window.Shiny && typeof window.Shiny.setInputValue === 'function')) return;
            window.Shiny.setInputValue('cat_location_set', {
                cat_id: catId,
                direction: direction,
                nonce: Date.now()
            }, { priority: 'event' });
        });
        setInterval(tickLocationTimes, 15000);
        tickLocationTimes();
    }

    function installCatLocationResync() {
        if (!onceFlag(window, '__khCatLocationResync')) return;

        function requestResync(delayMs) {
            setTimeout(function () {
                if (!(window.Shiny && typeof window.Shiny.setInputValue === 'function')) return;
                window.Shiny.setInputValue('cat_location_resync', Date.now(), {
                    priority: 'event'
                });
            }, delayMs || 0);
        }

        document.addEventListener('shiny:connected', function () {
            requestResync(0);
        });
        window.addEventListener('pageshow', function (e) {
            if (e.persisted) requestResync(250);
        });
        document.addEventListener('visibilitychange', function () {
            if (document.visibilityState === 'visible') requestResync(250);
        });
    }

    function installLogDownloadOverlay() {
        if (!onceFlag(window, '__khLogDownloadOverlay')) return;

        function hideOverlay() {
            var el = document.getElementById('kh-log-download-overlay');
            if (el) el.hidden = true;
        }

        function showOverlay(link) {
            var title = link.getAttribute('data-kh-prepare-title') || 'Preparing download';
            var body = link.getAttribute('data-kh-prepare-body') || 'Creating the log archive. This may take a moment.';
            var el = document.getElementById('kh-log-download-overlay');
            if (!el) {
                el = document.createElement('div');
                el.id = 'kh-log-download-overlay';
                el.className = 'kh-log-download-overlay';
                el.hidden = true;
                el.setAttribute('role', 'dialog');
                el.setAttribute('aria-modal', 'true');
                el.setAttribute('aria-labelledby', 'kh-log-download-title');
                el.innerHTML =
                    '<div class="kh-log-download-dialog">' +
                    '<h4 id="kh-log-download-title"></h4>' +
                    '<p id="kh-log-download-body"></p>' +
                    '<div class="spinner-container"><div class="spinner"></div></div>' +
                    '</div>';
                document.body.appendChild(el);
            }
            var titleEl = document.getElementById('kh-log-download-title');
            var bodyEl = document.getElementById('kh-log-download-body');
            if (titleEl) titleEl.textContent = title;
            if (bodyEl) bodyEl.textContent = body;
            el.hidden = false;
        }

        document.addEventListener('click', function (e) {
            var t = e.target;
            if (!t || !t.closest) return;
            var link = t.closest('a.shiny-download-link');
            if (!link || !/download_logfile$/.test(link.id || '')) return;
            if (link.classList.contains('disabled')) return;
            var href = link.getAttribute('href') || '';
            if (href.indexOf('/download/') === -1) return;
            showOverlay(link);
        }, true);

        function registerHandler() {
            if (window.__khLogDownloadHandler) return true;
            if (!(window.Shiny && typeof window.Shiny.addCustomMessageHandler === 'function')) {
                return false;
            }
            try {
                // Shiny requires the handler to take exactly one argument.
                window.Shiny.addCustomMessageHandler('log-download-finished', function (message) {
                    hideOverlay();
                    return message;
                });
            } catch (err) {
                return false;
            }
            window.__khLogDownloadHandler = true;
            return true;
        }

        if (!registerHandler()) {
            document.addEventListener('shiny:connected', function () {
                registerHandler();
            });
            var tries = 0;
            var timer = setInterval(function () {
                tries += 1;
                if (registerHandler() || tries > 40) clearInterval(timer);
            }, 250);
        }
    }

    window.kittyhackServerUI = window.kittyhackServerUI || {};
    window.kittyhackServerUI.initAll = initAll;

    // Auto-install
    installCatLocationClicks();
    installCatLocationResync();
    installLogDownloadOverlay();
    installMutationInit();
})();
