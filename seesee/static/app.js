// SeeSee — Alpine.js components, keyboard shortcuts, relative timestamps

// ---------------------------------------------------------------------------
// Toast notification manager
// ---------------------------------------------------------------------------
function toastManager() {
    return {
        toasts: [],
        _counter: 0,
        addToast(detail) {
            const id = ++this._counter;
            const toast = { id, message: detail.message, type: detail.type || 'success', visible: true };
            this.toasts.push(toast);
            setTimeout(() => this.removeToast(id), 4000);
        },
        removeToast(id) {
            const toast = this.toasts.find(t => t.id === id);
            if (toast) toast.visible = false;
            setTimeout(() => { this.toasts = this.toasts.filter(t => t.id !== id); }, 300);
        }
    };
}

// Helper to dispatch toast events from anywhere
function showToast(message, type) {
    window.dispatchEvent(new CustomEvent('toast', { detail: { message, type: type || 'success' } }));
}

// ---------------------------------------------------------------------------
// Click-to-copy helper
// ---------------------------------------------------------------------------
function _copyFallback(text) {
    // Fallback for non-secure contexts where navigator.clipboard is unavailable
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
        document.execCommand('copy');
    } finally {
        document.body.removeChild(ta);
    }
}

function copyToClipboard(text, buttonEl) {
    // Defensive normalization: credential fields should never include
    // surrounding whitespace, and trimming avoids accidental padded copies.
    var normalizedText = (typeof text === 'string') ? text.trim() : String(text ?? '');

    function onSuccess() {
        showToast('Copied to clipboard');
        if (buttonEl) {
            var icon = buttonEl.querySelector('.copy-icon');
            var check = buttonEl.querySelector('.check-icon');
            if (icon && check) {
                icon.classList.add('hidden');
                check.classList.remove('hidden');
                setTimeout(function() {
                    icon.classList.remove('hidden');
                    check.classList.add('hidden');
                }, 1500);
            }
        }
    }

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(normalizedText).then(onSuccess).catch(function() {
            try { _copyFallback(normalizedText); onSuccess(); }
            catch (e) { showToast('Failed to copy', 'error'); }
        });
    } else {
        try { _copyFallback(normalizedText); onSuccess(); }
        catch (e) { showToast('Failed to copy', 'error'); }
    }
}

// ---------------------------------------------------------------------------
// Copy code block helper — reads text from nearest <pre> element
// ---------------------------------------------------------------------------
function copyCodeBlock(buttonEl) {
    var pre = buttonEl.closest('.relative').querySelector('pre');
    if (pre) copyToClipboard(pre.textContent.trim(), buttonEl);
}

// ---------------------------------------------------------------------------
// Declarative behaviour. Values travel in data-* attributes, never inside inline
// JavaScript: logged email is untrusted, and HTML escaping does not protect a
// string inside an onclick.
//   data-copy="text"    copy that text        data-copy-code   copy the nearest <pre>
//   data-href (on tr)   row opens that page   data-no-row-nav  cell opts out of it
//   data-autosubmit     submit on change      data-toast       show a toast on load
// ---------------------------------------------------------------------------
document.addEventListener('click', function(e) {
    var copy = e.target.closest('[data-copy]');
    if (copy) { copyToClipboard(copy.dataset.copy, copy); return; }
    var code = e.target.closest('[data-copy-code]');
    if (code) { copyCodeBlock(code); return; }
    var row = e.target.closest('tr[data-href]');
    if (row && !e.target.closest('a, button, input, select, label, [data-no-row-nav]')) {
        window.location = row.dataset.href;
    }
});

document.addEventListener('change', function(e) {
    if (e.target.matches('[data-autosubmit]')) e.target.form.requestSubmit();
});

document.addEventListener('DOMContentLoaded', function() {
    document.querySelectorAll('[data-toast]').forEach(function(el) { showToast(el.dataset.toast); });
});

// ---------------------------------------------------------------------------
// Email preview frame (data-email-preview). The frame cannot run scripts, so the
// page sizes it and prepares its links from outside.
// ---------------------------------------------------------------------------
function prepareEmailPreview(frame) {
    var doc = frame.contentDocument;
    if (!doc || !doc.body) return;
    frame.style.height = Math.max(160, doc.body.scrollHeight + 32) + 'px';
    // Most sites refuse to load inside a frame, so email links open in a new tab.
    // Called through the prototype: <form name="querySelectorAll"> in an email hides doc's own.
    Document.prototype.querySelectorAll.call(doc, 'a[href], area[href]').forEach(function(link) {
        // Logged email is untrusted: drop javascript:, data:, and other schemes.
        if (!['http:', 'https:', 'mailto:', 'tel:'].includes(link.protocol)) {
            link.removeAttribute('href');
            return;
        }
        var inPage = link.getAttribute('href').startsWith('#');
        link.target = inPage ? '_self' : '_blank';
        link.rel = 'noopener noreferrer';
    });
}

document.addEventListener('DOMContentLoaded', function() {
    var toggle = document.querySelector('[data-remote-images]');
    if (toggle) toggle.checked = localStorage.getItem('seesee-remote-images') !== 'off';
    document.querySelectorAll('[data-email-preview]').forEach(function(frame) {
        // The address is set here, not in the page, so that nothing is fetched
        // before the saved choice about remote images is known.
        function load() {
            var hide = toggle && !toggle.checked;
            // replace() keeps the frame out of the browser history
            frame.contentWindow.location.replace(frame.dataset.src + (hide ? '?images=0' : ''));
        }
        frame.addEventListener('load', function() { prepareEmailPreview(frame); });
        load();
        if (toggle) toggle.addEventListener('change', function() {
            localStorage.setItem('seesee-remote-images', toggle.checked ? 'on' : 'off');
            load();
        });
    });
});

// ---------------------------------------------------------------------------
// Keyboard shortcuts (/, j, k, Enter, Esc)
// ---------------------------------------------------------------------------
document.addEventListener('keydown', function(e) {
    const tag = document.activeElement.tagName;
    const isTyping = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag);

    // / — focus search (global, prevent typing / into the input)
    if (e.key === '/' && !isTyping) {
        const searchInput = document.querySelector('input[name="q"]');
        if (searchInput) {
            e.preventDefault();
            searchInput.focus();
            searchInput.select();
        }
        return;
    }

    // Esc — blur inputs, close modals
    if (e.key === 'Escape') {
        if (isTyping) {
            document.activeElement.blur();
            return;
        }
        return;
    }

    // j/k/Enter — only work when not typing and on pages with navigable rows
    if (isTyping) return;

    const rows = document.querySelectorAll('tbody tr[data-href]');
    if (rows.length === 0) return;

    const highlighted = document.querySelector('tbody tr.keyboard-highlight');
    let currentIdx = -1;
    if (highlighted) {
        rows.forEach((row, i) => { if (row === highlighted) currentIdx = i; });
    }

    if (e.key === 'j') {
        e.preventDefault();
        const nextIdx = Math.min(currentIdx + 1, rows.length - 1);
        _highlightRow(rows, nextIdx);
    } else if (e.key === 'k') {
        e.preventDefault();
        const prevIdx = Math.max(currentIdx - 1, 0);
        _highlightRow(rows, prevIdx);
    } else if (e.key === 'Enter' && highlighted) {
        e.preventDefault();
        const href = highlighted.getAttribute('data-href');
        if (href) window.location = href;
    }
});

function _highlightRow(rows, idx) {
    rows.forEach(row => {
        row.classList.remove('keyboard-highlight', 'ring-2', 'ring-inset', 'ring-accent/50');
    });
    if (idx >= 0 && idx < rows.length) {
        const row = rows[idx];
        row.classList.add('keyboard-highlight', 'ring-2', 'ring-inset', 'ring-accent/50');
        row.scrollIntoView({ block: 'nearest' });
    }
}

// ---------------------------------------------------------------------------
// Relative timestamps — all stored timestamps are UTC
// ---------------------------------------------------------------------------
function _parseUtcTimestamp(isoString) {
    if (!isoString) return null;
    // Ensure the string is interpreted as UTC: append Z if no timezone indicator
    var s = isoString;
    if (!s.endsWith('Z') && !s.includes('+') && !/\d{2}:\d{2}$/.test(s.slice(-6))) {
        s = s + 'Z';
    }
    return new Date(s);
}

function relativeTime(isoString) {
    var date = _parseUtcTimestamp(isoString);
    if (!date || isNaN(date.getTime())) return '';
    var now = new Date();
    var diffMs = now - date;
    var diffSec = Math.floor(diffMs / 1000);
    var diffMin = Math.floor(diffSec / 60);
    var diffHr = Math.floor(diffMin / 60);
    var diffDay = Math.floor(diffHr / 24);

    if (diffSec < 60) return 'just now';
    if (diffMin < 60) return diffMin + ' minute' + (diffMin === 1 ? '' : 's') + ' ago';
    if (diffHr < 24) return diffHr + ' hour' + (diffHr === 1 ? '' : 's') + ' ago';
    if (diffDay === 1) return 'yesterday';
    if (diffDay < 30) return diffDay + ' day' + (diffDay === 1 ? '' : 's') + ' ago';

    // Fall back to short date in user's local timezone
    var months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    return months[date.getMonth()] + ' ' + date.getDate();
}

function _formatLocalDateTime(date) {
    // Format in the browser's local timezone with timezone label
    try {
        return date.toLocaleString(undefined, {
            month: 'short', day: 'numeric', year: 'numeric',
            hour: 'numeric', minute: '2-digit', timeZoneName: 'short'
        });
    } catch (e) {
        return date.toString();
    }
}

function _formatUtcDateTime(date) {
    // Format as UTC with timezone label
    try {
        return date.toLocaleString(undefined, {
            month: 'short', day: 'numeric', year: 'numeric',
            hour: 'numeric', minute: '2-digit',
            timeZone: 'UTC', timeZoneName: 'short'
        });
    } catch (e) {
        return date.toISOString().replace('T', ' ').substring(0, 19) + ' UTC';
    }
}

function updateRelativeTimes() {
    document.querySelectorAll('[data-timestamp]').forEach(function(el) {
        var iso = el.getAttribute('data-timestamp');
        var date = _parseUtcTimestamp(iso);
        if (!date || isNaN(date.getTime())) return;

        el.textContent = relativeTime(iso);

        // Tooltip: show local time (and UTC if different from local)
        var localStr = _formatLocalDateTime(date);
        var utcStr = _formatUtcDateTime(date);
        if (localStr !== utcStr) {
            el.setAttribute('title', localStr + '\n' + utcStr);
        } else {
            el.setAttribute('title', utcStr);
        }
    });
}

// Run on load and every 30 seconds
document.addEventListener('DOMContentLoaded', function() {
    updateRelativeTimes();
    setInterval(updateRelativeTimes, 30000);
});

// Also run when Alpine.js has initialized (for dynamic content)
document.addEventListener('alpine:init', function() {
    setTimeout(updateRelativeTimes, 100);
});

// Forms that destroy something ask first: <form data-confirm="Question?">.
// Runs first (capture), so a form that is not sent does not show "Running...".
document.addEventListener('submit', function(event) {
    const question = event.target.getAttribute('data-confirm');
    if (question && !window.confirm(question)) {
        event.preventDefault();
        event.stopImmediatePropagation();
    }
}, true);

// ---------------------------------------------------------------------------
// Dialogs: <div x-show="open" x-dialog="open">. Announces the dialog, moves focus
// into it and back, keeps Tab inside, and closes it with Esc.
// ---------------------------------------------------------------------------
document.addEventListener('alpine:init', function() {
    Alpine.directive('dialog', function(el, { expression }, { effect, evaluate, evaluateLater }) {
        const isOpen = evaluateLater(expression);
        const heading = el.querySelector('h2');
        let opener = null;
        el.setAttribute('role', 'dialog');
        el.setAttribute('aria-modal', 'true');
        if (heading) {
            heading.id = heading.id || 'dialog-' + expression;
            el.setAttribute('aria-labelledby', heading.id);
        }
        function controls() {
            return Array.from(el.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea'))
                .filter(function(item) { return !item.disabled && item.offsetParent !== null; });
        }
        effect(function() {
            isOpen(function(open) {
                if (open && !opener) {
                    opener = document.activeElement;
                    // After x-show has made it visible. A field first, else the first
                    // button of the footer, which is Cancel.
                    setTimeout(function() {
                        const first = el.querySelector('input:not([type=hidden]), select') || controls()[0];
                        if (first) first.focus();
                    }, 50);
                } else if (!open && opener) {
                    opener.focus();
                    opener = null;
                }
            });
        });
        el.addEventListener('keydown', function(event) {
            if (event.key === 'Escape') {
                event.stopPropagation();
                evaluate(expression + ' = null');
            } else if (event.key === 'Tab') {
                const items = controls();
                const edge = event.shiftKey ? items[0] : items[items.length - 1];
                if (document.activeElement === edge) {
                    event.preventDefault();
                    (event.shiftKey ? items[items.length - 1] : items[0]).focus();
                }
            }
        });
    });
});

// "Back to emails" returns to the list as it was: same filters, sorting, and page.
document.addEventListener('DOMContentLoaded', function() {
    if (window.location.pathname === '/emails') {
        const params = new URLSearchParams(window.location.search);
        ['deleted', 'bulk_deleted'].forEach(function(name) { params.delete(name); });
        sessionStorage.setItem('seesee-email-list', params.toString());
    } else if (!window.location.pathname.startsWith('/emails/')) {
        sessionStorage.removeItem('seesee-email-list');
    }
    const back = document.querySelector('[data-back-to-list]');
    const list = sessionStorage.getItem('seesee-email-list');
    if (back && list) back.href = '/emails?' + list;
});

// Flash message → toast bridge: detect query params and fire toasts
// Note: credentials (created, rotated_key) use server-side flash cookies
// and fire toasts via data-toast elements in templates instead.
document.addEventListener('DOMContentLoaded', function() {
    const params = new URLSearchParams(window.location.search);
    if (params.has('tracking_cleared')) {
        showToast('Open and click records deleted');
    }
    if (params.has('purged')) {
        showToast('All emails purged');
    }
    if (params.has('deleted')) {
        showToast('Email deleted');
    }
    if (params.has('bulk_deleted')) {
        var n = params.get('bulk_deleted');
        showToast('Deleted ' + n + ' email' + (n === '1' ? '' : 's'));
    }
    if (params.has('cleanup')) {
        showToast('Cleanup completed');
    }
});
