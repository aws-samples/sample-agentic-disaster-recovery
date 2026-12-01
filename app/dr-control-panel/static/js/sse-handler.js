/**
 * SSE Connection Handler
 *
 * Manages Server-Sent Events connections for real-time workflow updates.
 * Features:
 * - Detects SSE close/error and updates the connection status indicator
 * - Activates fallback polling (hx-trigger="every 10s") when disconnected
 * - Attempts reconnection with exponential backoff (2s, 4s, 8s, 16s, max 60s)
 * - Deactivates fallback polling when SSE reconnects
 * - Detects browser online/offline state, shows offline banner
 * - Queues user actions (e.g., approval submissions) in localStorage when offline
 * - Replays queued actions when connectivity is restored
 */

(function () {
    "use strict";

    // --- Constants -----------------------------------------------------------

    var STATUS_CONNECTED = "connected";
    var STATUS_DISCONNECTED = "disconnected";
    var STATUS_RECONNECTING = "reconnecting";

    var INITIAL_BACKOFF_MS = 2000;
    var MAX_BACKOFF_MS = 60000;
    var BACKOFF_MULTIPLIER = 2;

    var OFFLINE_QUEUE_KEY = "dr_offline_action_queue";

    // --- State ---------------------------------------------------------------

    var reconnectTimer = null;
    var currentBackoff = INITIAL_BACKOFF_MS;
    var reconnectAttempts = 0;
    var isConnected = false;
    var isBrowserOnline = navigator.onLine;
    var sseSource = null;

    // --- Connection Status UI ------------------------------------------------

    /**
     * Update the connection status indicator in the nav bar.
     * @param {"connected"|"disconnected"|"reconnecting"} status
     */
    function setConnectionStatus(status) {
        var container = document.getElementById("connection-status");
        if (!container) return;

        var indicator = container.querySelector(".connection-indicator");
        var text = container.querySelector(".connection-text");

        if (indicator) {
            indicator.classList.remove(STATUS_CONNECTED, STATUS_DISCONNECTED, STATUS_RECONNECTING);
            indicator.classList.add(status);
            indicator.title = status.charAt(0).toUpperCase() + status.slice(1);
        }

        if (text) {
            var labels = {
                connected: "Connected",
                disconnected: "Disconnected",
                reconnecting: "Reconnecting\u2026",
            };
            text.textContent = labels[status] || status;
        }
    }

    // --- Offline Banner UI ---------------------------------------------------

    /**
     * Show the offline banner to inform the user they are offline.
     */
    function showOfflineBanner() {
        var banner = document.getElementById("offline-banner");
        if (banner) {
            banner.classList.add("visible");
            banner.setAttribute("aria-hidden", "false");
        }
    }

    /**
     * Hide the offline banner when connectivity is restored.
     */
    function hideOfflineBanner() {
        var banner = document.getElementById("offline-banner");
        if (banner) {
            banner.classList.remove("visible");
            banner.setAttribute("aria-hidden", "true");
        }
    }

    // --- Offline Action Queue (localStorage) ---------------------------------

    /**
     * Retrieve the queued actions from localStorage.
     * @returns {Array} Array of queued action objects
     */
    function getQueuedActions() {
        try {
            var raw = localStorage.getItem(OFFLINE_QUEUE_KEY);
            return raw ? JSON.parse(raw) : [];
        } catch (e) {
            return [];
        }
    }

    /**
     * Save the action queue to localStorage.
     * @param {Array} queue
     */
    function saveQueuedActions(queue) {
        try {
            localStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(queue));
        } catch (e) {
            // localStorage may be full or unavailable — silently fail
        }
    }

    /**
     * Queue a user action for later replay when connectivity is restored.
     * Each action stores the HTTP method, URL, body, and a timestamp.
     * @param {object} action - { method, url, body, timestamp }
     */
    function queueAction(action) {
        var queue = getQueuedActions();
        queue.push(action);
        saveQueuedActions(queue);
    }

    /**
     * Replay all queued actions by sending them as fetch requests.
     * Actions are replayed in FIFO order. Successfully sent actions are
     * removed from the queue. Failed actions remain for the next attempt.
     */
    function flushQueuedActions() {
        var queue = getQueuedActions();
        if (queue.length === 0) return;

        // Clear the queue immediately to avoid duplicate replays
        saveQueuedActions([]);

        var failedActions = [];

        queue.forEach(function (action) {
            var options = {
                method: action.method || "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
            };
            if (action.body) {
                options.body = action.body;
            }

            fetch(action.url, options)
                .then(function (response) {
                    if (!response.ok) {
                        // Non-2xx response — action failed, re-queue
                        failedActions.push(action);
                    }
                })
                .catch(function () {
                    // Network error — re-queue for next attempt
                    failedActions.push(action);
                })
                .finally(function () {
                    // After processing all, persist any failures back
                    if (failedActions.length > 0) {
                        var existing = getQueuedActions();
                        saveQueuedActions(existing.concat(failedActions));
                        failedActions = [];
                    }
                });
        });
    }

    /**
     * Intercept HTMX requests when offline and queue them instead.
     * This hooks into htmx:beforeRequest to prevent sending when offline.
     */
    function setupOfflineInterceptor() {
        document.body.addEventListener("htmx:beforeRequest", function (evt) {
            if (isBrowserOnline) return; // Online — let request proceed normally

            var xhr = evt.detail;
            var elt = evt.detail.elt;

            // Only queue POST requests (user actions like approvals)
            var verb = (evt.detail.verb || "").toUpperCase();
            if (verb !== "POST") return;

            // Prevent the request from being sent
            evt.preventDefault();

            // Extract request details for queuing
            var url = evt.detail.pathInfo
                ? evt.detail.pathInfo.requestPath
                : (evt.detail.path || "");
            var body = evt.detail.requestConfig
                ? evt.detail.requestConfig.parameters
                : "";

            // Serialize form data if it's an object
            if (typeof body === "object" && body !== null) {
                var params = new URLSearchParams();
                Object.keys(body).forEach(function (key) {
                    params.append(key, body[key]);
                });
                body = params.toString();
            }

            queueAction({
                method: "POST",
                url: url,
                body: body,
                timestamp: new Date().toISOString(),
            });

            // Provide user feedback that the action was queued
            if (elt) {
                var feedback = elt.closest(".card, .approval-gate-container, form");
                if (feedback) {
                    var notice = document.createElement("div");
                    notice.className = "offline-queued-notice";
                    notice.textContent = "Action queued. It will be submitted when you\u2019re back online.";
                    // Avoid duplicate notices
                    var existing = feedback.querySelector(".offline-queued-notice");
                    if (!existing) {
                        feedback.appendChild(notice);
                    }
                }
            }
        });
    }

    // --- Fallback Polling Control ---------------------------------------------

    /**
     * Enable or disable the fallback polling element.
     * When SSE is disconnected, the hidden polling div activates to keep
     * the workflow progress updated via standard HTMX polling every 10s.
     * @param {boolean} enable
     */
    function toggleFallbackPolling(enable) {
        var fallback = document.getElementById("workflow-progress-fallback");
        if (!fallback) return;

        if (enable) {
            fallback.style.display = "block";
            // Trigger HTMX to start processing the polling trigger
            if (window.htmx) {
                htmx.process(fallback);
            }
        } else {
            fallback.style.display = "none";
        }
    }

    // --- Reconnection Logic --------------------------------------------------

    /**
     * Clear any pending reconnection timer.
     */
    function clearReconnectTimer() {
        if (reconnectTimer !== null) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
    }

    /**
     * Reset backoff state after a successful connection.
     */
    function resetBackoff() {
        currentBackoff = INITIAL_BACKOFF_MS;
        reconnectAttempts = 0;
        clearReconnectTimer();
    }

    /**
     * Calculate the next backoff delay with exponential increase.
     * @returns {number} Delay in milliseconds
     */
    function getNextBackoff() {
        var delay = currentBackoff;
        currentBackoff = Math.min(currentBackoff * BACKOFF_MULTIPLIER, MAX_BACKOFF_MS);
        return delay;
    }

    /**
     * Schedule a reconnection attempt using exponential backoff.
     * Finds the SSE container element and forces HTMX to re-establish
     * the SSE connection by removing and re-adding the sse-connect attribute.
     */
    function scheduleReconnect() {
        clearReconnectTimer();

        var sseContainer = document.querySelector("[sse-connect]");
        if (!sseContainer) return;

        var delay = getNextBackoff();
        reconnectAttempts++;

        setConnectionStatus(STATUS_RECONNECTING);

        reconnectTimer = setTimeout(function () {
            // Only attempt reconnect if still disconnected
            if (isConnected) return;

            var sseUrl = sseContainer.getAttribute("sse-connect");
            if (!sseUrl) return;

            // Force HTMX to re-establish the SSE connection by
            // removing and re-adding the attribute, then reprocessing
            sseContainer.removeAttribute("sse-connect");

            // Use requestAnimationFrame to ensure DOM update before re-adding
            requestAnimationFrame(function () {
                sseContainer.setAttribute("sse-connect", sseUrl);
                if (window.htmx) {
                    htmx.process(sseContainer);
                }
            });
        }, delay);
    }

    // --- Event Handlers ------------------------------------------------------

    /**
     * Handle successful SSE connection.
     */
    function handleConnected() {
        isConnected = true;
        resetBackoff();
        setConnectionStatus(STATUS_CONNECTED);
        toggleFallbackPolling(false);
    }

    /**
     * Handle SSE disconnection or error.
     */
    function handleDisconnected() {
        if (!isConnected && reconnectTimer !== null) {
            // Already handling reconnection
            return;
        }

        isConnected = false;
        setConnectionStatus(STATUS_DISCONNECTED);
        toggleFallbackPolling(true);
        scheduleReconnect();
    }

    // --- HTMX SSE Event Listeners --------------------------------------------

    // HTMX fires these events on the SSE extension lifecycle
    document.body.addEventListener("htmx:sseOpen", function () {
        handleConnected();
    });

    document.body.addEventListener("htmx:sseError", function (evt) {
        // sseError fires on connection errors — trigger reconnection
        handleDisconnected();
    });

    document.body.addEventListener("htmx:sseClose", function () {
        handleDisconnected();
    });

    // Also listen for the beforeSwap to confirm we're receiving data
    document.body.addEventListener("htmx:sseBeforeMessage", function () {
        // If we receive a message, we're definitely connected
        if (!isConnected) {
            handleConnected();
        }
    });

    // --- Browser Online/Offline Detection ------------------------------------

    window.addEventListener("online", function () {
        isBrowserOnline = true;
        hideOfflineBanner();

        // Remove any queued-action notices from the DOM
        var notices = document.querySelectorAll(".offline-queued-notice");
        notices.forEach(function (el) { el.remove(); });

        // Flush queued actions now that we're back online
        flushQueuedActions();

        // Attempt SSE reconnection immediately
        if (!isConnected) {
            currentBackoff = INITIAL_BACKOFF_MS;
            scheduleReconnect();
        }
    });

    window.addEventListener("offline", function () {
        isBrowserOnline = false;
        showOfflineBanner();

        // Mark SSE as disconnected, don't attempt reconnect while offline
        isConnected = false;
        clearReconnectTimer();
        setConnectionStatus(STATUS_DISCONNECTED);
        toggleFallbackPolling(false); // No point polling when offline
    });

    // --- Page Visibility Handling --------------------------------------------

    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible" && !isConnected && isBrowserOnline) {
            // User returned to the tab — try reconnecting sooner
            currentBackoff = INITIAL_BACKOFF_MS;
            scheduleReconnect();
        }
    });

    // --- HTMX Request Timeout Handling ----------------------------------------

    /**
     * Handle HTMX request timeouts (30-second timeout).
     * Displays a user-friendly timeout message with a retry button that
     * re-triggers the original request.
     */
    document.body.addEventListener("htmx:timeout", function (evt) {
        var elt = evt.detail.elt;
        var target = evt.detail.target;
        var xhr = evt.detail.xhr;

        // Build a timeout message with a retry button
        var timeoutHtml =
            '<div class="timeout-message" role="alert">' +
                '<div class="timeout-message-content">' +
                    '<span class="timeout-icon" aria-hidden="true">&#9202;</span>' +
                    '<div class="timeout-text">' +
                        '<p class="timeout-title">Request timed out</p>' +
                        '<p class="timeout-detail">The server took too long to respond. This may be due to high load or a network issue.</p>' +
                    '</div>' +
                '</div>' +
                '<button class="btn btn-primary btn-retry-timeout" type="button">Retry</button>' +
            '</div>';

        // Insert the timeout message into the target element (or near the triggering element)
        var insertTarget = target || elt;
        if (insertTarget) {
            // Remove any existing timeout messages in the same container
            var existingMsg = insertTarget.querySelector(".timeout-message");
            if (existingMsg) {
                existingMsg.remove();
            }

            // If the target is the element itself, insert after it; otherwise swap into target
            if (insertTarget === elt) {
                elt.insertAdjacentHTML("afterend", timeoutHtml);
                var msgEl = elt.nextElementSibling;
            } else {
                insertTarget.insertAdjacentHTML("beforeend", timeoutHtml);
                var msgEl = insertTarget.querySelector(".timeout-message:last-child");
            }

            // Attach retry handler to the button
            if (msgEl) {
                var retryBtn = msgEl.querySelector(".btn-retry-timeout");
                if (retryBtn) {
                    retryBtn.addEventListener("click", function () {
                        // Remove the timeout message
                        msgEl.remove();
                        // Re-trigger the original HTMX request on the element
                        if (window.htmx && elt) {
                            // Determine the appropriate verb and path from the element's hx-* attributes
                            var verb = elt.getAttribute("hx-get") ? "get" :
                                       elt.getAttribute("hx-post") ? "post" :
                                       elt.getAttribute("hx-put") ? "put" :
                                       elt.getAttribute("hx-delete") ? "delete" :
                                       elt.getAttribute("hx-patch") ? "patch" : null;

                            if (verb) {
                                // Use htmx.ajax to re-issue the exact same request
                                var path = elt.getAttribute("hx-" + verb);
                                var hxTarget = elt.getAttribute("hx-target");
                                var swapTarget = hxTarget ? document.querySelector(hxTarget) : (target || elt);
                                htmx.ajax(verb.toUpperCase(), path, {
                                    target: swapTarget,
                                    swap: elt.getAttribute("hx-swap") || "innerHTML"
                                });
                            } else {
                                // Fallback: simulate a click to re-trigger the element's default behavior
                                htmx.trigger(elt, "click");
                            }
                        }
                    });
                }
            }
        }
    });

    // --- Initialization ------------------------------------------------------

    // Set up the offline request interceptor
    setupOfflineInterceptor();

    // If the page loads while already offline, show the banner immediately
    if (!navigator.onLine) {
        isBrowserOnline = false;
        showOfflineBanner();
    }

    // If there are queued actions from a previous session and we're online, flush them
    if (navigator.onLine && getQueuedActions().length > 0) {
        flushQueuedActions();
    }

    // --- Cleanup on Page Unload ----------------------------------------------

    window.addEventListener("beforeunload", function () {
        clearReconnectTimer();
    });

})();
