"use strict";

(() => {
  const STATUSES = ["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"];
  const PRIORITIES = ["LOW", "MEDIUM", "HIGH", "URGENT"];
  const CATEGORIES = ["HARDWARE", "SOFTWARE", "NETWORK", "ACCESS", "OTHER"];
  const STATUS_LABELS = {
    OPEN: "Open",
    IN_PROGRESS: "In Progress",
    RESOLVED: "Resolved",
    CLOSED: "Closed",
  };
  const PRIORITY_LABELS = {
    LOW: "Low",
    MEDIUM: "Medium",
    HIGH: "High",
    URGENT: "Urgent",
  };
  const CATEGORY_LABELS = {
    HARDWARE: "Hardware",
    SOFTWARE: "Software",
    NETWORK: "Network",
    ACCESS: "Access",
    OTHER: "Other",
  };
  const NEXT_STATUS = {
    OPEN: "IN_PROGRESS",
    IN_PROGRESS: "RESOLVED",
    RESOLVED: "CLOSED",
    CLOSED: null,
  };
  const ALLOWED_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"];
  const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
  const CONTENT_TYPE_LABELS = {
    "image/png": "PNG image",
    "image/jpeg": "JPEG image",
    "image/gif": "GIF image",
    "image/webp": "WebP image",
    "application/pdf": "PDF document",
  };
  const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
  const COMMENT_MAX_LENGTH = 2000;
  const THUMBNAIL_POLL_INTERVAL_MS = 2000;
  const THUMBNAIL_POLL_TIMEOUT_MS = 30000;

  const state = {
    filters: { status: "", priority: "", category: "" },
    tickets: [],
    ticketsSeq: 0,
    ticketsLoading: false,
    ticketsError: null,
    ticketsLoaded: false,
    dashboard: null,
    dashboardSeq: 0,
    dashboardLoading: false,
    dashboardError: null,
    dashboardLoaded: false,
    selectedId: null,
    ticket: null,
    detailSeq: 0,
    detailLoading: false,
    detailError: null,
    statusUpdating: false,
    statusError: null,
    commentDraft: "",
    commentSubmitting: false,
    commentError: null,
    focusComment: false,
    uploadBusy: false,
    uploadMessage: "",
    uploadError: null,
    replaceOpen: false,
    pollToken: 0,
    thumbnailPolling: false,
    pollTimedOut: false,
    createSubmitting: false,
    createError: null,
  };

  const els = {
    dashboardBody: document.getElementById("dashboard-body"),
    createForm: document.getElementById("create-ticket-form"),
    createSubmit: document.getElementById("create-submit"),
    createFeedback: document.getElementById("create-feedback"),
    ticketTitle: document.getElementById("ticket-title"),
    ticketDescription: document.getElementById("ticket-description"),
    ticketCategory: document.getElementById("ticket-category"),
    ticketPriority: document.getElementById("ticket-priority"),
    filterStatus: document.getElementById("filter-status"),
    filterPriority: document.getElementById("filter-priority"),
    filterCategory: document.getElementById("filter-category"),
    ticketsRegion: document.getElementById("tickets-region"),
    detailPanel: document.getElementById("detail-panel"),
    detailCard: document.getElementById("detail-card"),
  };

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));
  }

  function escapeMultiline(value) {
    return escapeHtml(value).replace(/\r?\n/g, "<br>");
  }

  function slug(value) {
    return String(value).toLowerCase().replace(/_/g, "-");
  }

  function delay(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
  }

  function formatDate(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function formatTableDate(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function loadingMarkup(message) {
    return `<div class="state state-loading" role="status"><span class="spinner" aria-hidden="true"></span><span>${escapeHtml(message)}</span></div>`;
  }

  function errorMarkup(message, action, label = "Retry") {
    return `<div class="state state-error" role="alert"><p>${escapeHtml(message)}</p><button type="button" class="btn btn-secondary btn-small" data-action="${action}">${escapeHtml(label)}</button></div>`;
  }

  async function api(path, options = {}) {
    let response;
    try {
      response = await fetch(path, { cache: "no-store", ...options });
    } catch (error) {
      throw new Error("Network error — could not reach the TicketDesk API.");
    }
    let data = null;
    const text = await response.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        data = null;
      }
    }
    if (!response.ok) {
      let detail = "";
      if (data && data.detail !== undefined) {
        detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
      throw new Error(detail || `Request failed (HTTP ${response.status}).`);
    }
    return data;
  }

  // ---------- Dashboard ----------

  function tileMarkup(kind, key, label, count) {
    return `
      <div class="tile tile-${kind}-${slug(key)}">
        <span class="tile-label">${escapeHtml(label)}</span>
        <span class="tile-value">${Number(count) || 0}</span>
      </div>`;
  }

  function renderDashboard() {
    if (state.dashboardLoading) {
      els.dashboardBody.innerHTML = loadingMarkup("Loading dashboard counts…");
      return;
    }
    if (state.dashboardError) {
      els.dashboardBody.innerHTML = errorMarkup(
        `Could not load dashboard counts: ${state.dashboardError}`,
        "retry-dashboard",
      );
      return;
    }
    if (!state.dashboardLoaded || !state.dashboard) {
      els.dashboardBody.innerHTML = loadingMarkup("Loading dashboard counts…");
      return;
    }
    const byStatus = state.dashboard.by_status || {};
    const byPriority = state.dashboard.by_priority || {};
    els.dashboardBody.innerHTML = `
      <div class="dashboard-groups">
        <section class="count-group" aria-labelledby="status-counts-title">
          <h3 id="status-counts-title" class="count-group-title">By status</h3>
          <div class="tiles">
            ${STATUSES.map((key) => tileMarkup("status", key, STATUS_LABELS[key], byStatus[key])).join("")}
          </div>
        </section>
        <section class="count-group" aria-labelledby="priority-counts-title">
          <h3 id="priority-counts-title" class="count-group-title">By priority</h3>
          <div class="tiles">
            ${PRIORITIES.map((key) => tileMarkup("priority", key, PRIORITY_LABELS[key], byPriority[key])).join("")}
          </div>
        </section>
      </div>`;
  }

  async function loadDashboard() {
    const seq = ++state.dashboardSeq;
    state.dashboardLoading = true;
    state.dashboardError = null;
    renderDashboard();
    try {
      const data = await api("/api/dashboard/counts");
      if (seq !== state.dashboardSeq) return;
      state.dashboard = data;
      state.dashboardLoaded = true;
    } catch (error) {
      if (seq !== state.dashboardSeq) return;
      state.dashboardError = error.message;
    } finally {
      if (seq === state.dashboardSeq) {
        state.dashboardLoading = false;
        renderDashboard();
      }
    }
  }

  // ---------- Tickets list ----------

  function hasActiveFilters() {
    return Boolean(state.filters.status || state.filters.priority || state.filters.category);
  }

  function statusPill(status) {
    return `<span class="pill status-${slug(status)}">${escapeHtml(STATUS_LABELS[status] || status)}</span>`;
  }

  function priorityPill(priority) {
    return `<span class="pill priority-${slug(priority)}">${escapeHtml(PRIORITY_LABELS[priority] || priority)}</span>`;
  }

  function renderTickets() {
    if (state.ticketsLoading) {
      els.ticketsRegion.innerHTML = loadingMarkup("Loading tickets…");
      return;
    }
    if (state.ticketsError) {
      els.ticketsRegion.innerHTML = errorMarkup(
        `Could not load tickets: ${state.ticketsError}`,
        "retry-tickets",
      );
      return;
    }
    if (!state.tickets.length) {
      els.ticketsRegion.innerHTML = hasActiveFilters()
        ? `<div class="state state-empty"><p>No tickets match these filters.</p><p>Try choosing “All” in one of the filters.</p></div>`
        : `<div class="state state-empty"><p>No tickets yet.</p><p>Create the first ticket using the form above.</p></div>`;
      return;
    }
    const rows = state.tickets.map((ticket) => {
      const selected = ticket.id === state.selectedId;
      return `
        <tr class="ticket-row${selected ? " is-selected" : ""}" data-action="select-ticket" data-id="${ticket.id}" tabindex="0" aria-selected="${selected}">
          <td><button type="button" class="link-button" data-action="select-ticket" data-id="${ticket.id}">${escapeHtml(ticket.title)}</button></td>
          <td class="cell-category">${escapeHtml(CATEGORY_LABELS[ticket.category] || ticket.category)}</td>
          <td>${priorityPill(ticket.priority)}</td>
          <td>${statusPill(ticket.status)}</td>
          <td class="cell-created">${escapeHtml(formatTableDate(ticket.created_at))}</td>
        </tr>`;
    }).join("");
    els.ticketsRegion.innerHTML = `
      <div class="table-wrap">
        <table class="ticket-table">
          <thead>
            <tr>
              <th scope="col">Title</th>
              <th scope="col">Category</th>
              <th scope="col">Priority</th>
              <th scope="col">Status</th>
              <th scope="col">Created</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  }

  async function loadTickets() {
    const seq = ++state.ticketsSeq;
    state.ticketsLoading = true;
    state.ticketsError = null;
    renderTickets();
    const params = new URLSearchParams();
    Object.entries(state.filters).forEach(([key, value]) => {
      if (value) params.set(key, value);
    });
    const query = params.toString();
    try {
      const data = await api(`/api/tickets${query ? `?${query}` : ""}`);
      if (seq !== state.ticketsSeq) return;
      state.tickets = Array.isArray(data) ? data : [];
      state.ticketsLoaded = true;
    } catch (error) {
      if (seq !== state.ticketsSeq) return;
      state.ticketsError = error.message;
    } finally {
      if (seq === state.ticketsSeq) {
        state.ticketsLoading = false;
        renderTickets();
      }
    }
  }

  // ---------- Ticket detail ----------

  function cancelThumbnailPoll() {
    state.pollToken += 1;
    state.thumbnailPolling = false;
    state.pollTimedOut = false;
  }

  function emptyDetailMarkup() {
    return `
      <div class="detail-empty">
        <div class="detail-empty-icon" aria-hidden="true">#</div>
        <h3>Select a ticket</h3>
        <p>Choose a ticket from the list to see its description, comments, status steps, and attachment.</p>
      </div>`;
  }

  function statusActionMarkup(ticket) {
    const next = NEXT_STATUS[ticket.status];
    let action = "";
    if (next) {
      const label = state.statusUpdating
        ? "Updating…"
        : `Move to ${STATUS_LABELS[next]}`;
      action = `
        <button type="button" id="advance-status-button" class="btn btn-primary btn-small" data-action="advance-status" ${state.statusUpdating ? "disabled" : ""}>${label}</button>
        <p class="hint">Status moves forward one step at a time and cannot be reversed.</p>`;
    } else {
      action = `
        <button type="button" class="btn btn-secondary btn-small" disabled>Ticket closed</button>
        <p class="hint">No further status changes are available.</p>`;
    }
    const error = state.statusError
      ? `<div class="alert-error" role="alert">${escapeHtml(state.statusError)}</div>`
      : "";
    return `${action}${error}`;
  }

  function commentsMarkup(ticket) {
    const comments = Array.isArray(ticket.comments) ? ticket.comments : [];
    const timeline = comments.length
      ? `<ol class="timeline">${comments.map((comment) => `
          <li class="timeline-item">
            <div class="timeline-meta">
              <span class="timeline-author">${escapeHtml(comment.author)}</span>
              <time datetime="${escapeHtml(comment.created_at)}">${escapeHtml(formatDate(comment.created_at))}</time>
            </div>
            <p class="timeline-body">${escapeMultiline(comment.body)}</p>
          </li>`).join("")}</ol>`
      : `<p class="state state-empty">No comments yet. Add the first update below.</p>`;
    return `
      ${timeline}
      <form id="comment-form" class="comment-form">
        <label for="comment-body">Add a comment</label>
        <textarea id="comment-body" name="body" rows="2" maxlength="${COMMENT_MAX_LENGTH}" placeholder="Share an update or troubleshooting note" ${state.commentSubmitting ? "disabled" : ""}>${escapeHtml(state.commentDraft)}</textarea>
        <div class="form-actions">
          <button type="submit" id="comment-submit" class="btn btn-secondary btn-small" ${state.commentSubmitting ? "disabled" : ""}>${state.commentSubmitting ? "Posting…" : "Post comment"}</button>
        </div>
        ${state.commentError ? `<div class="alert-error" role="alert">${escapeHtml(state.commentError)}</div>` : ""}
      </form>`;
  }

  function uploadFormMarkup(hasAttachment) {
    return `
      <form id="upload-form" class="upload-form">
        <label for="attachment-file">${hasAttachment ? "Choose a replacement file" : "Choose a file"}</label>
        <input id="attachment-file" name="file" type="file" accept="image/png,image/jpeg,image/gif,image/webp,application/pdf" ${state.uploadBusy ? "disabled" : ""}>
        <p class="hint">Images (PNG, JPEG, GIF, WebP) or PDF, up to 10 MB.</p>
        <div class="form-actions">
          <button type="submit" id="upload-submit" class="btn btn-primary btn-small" ${state.uploadBusy ? "disabled" : ""}>${state.uploadBusy ? "Uploading…" : hasAttachment ? "Upload replacement" : "Upload"}</button>
        </div>
      </form>`;
  }

  function attachmentMarkup(ticket) {
    const attachment = ticket.attachment;
    if (!attachment) {
      return uploadFormMarkup(false);
    }
    const isImage = IMAGE_TYPES.includes(attachment.content_type);
    let preview;
    if (attachment.thumbnail_url) {
      preview = `<img class="attachment-thumb" src="${escapeHtml(attachment.thumbnail_url)}" alt="Thumbnail preview of ${escapeHtml(attachment.filename)}" width="160" height="160" loading="lazy">`;
    } else if (isImage) {
      preview = `<div class="file-badge file-badge-image" aria-hidden="true">IMG</div>`;
    } else {
      preview = `<div class="file-badge file-badge-pdf" aria-hidden="true">PDF</div>`;
    }

    let previewNote = "";
    if (isImage && !attachment.thumbnail_url) {
      if (state.thumbnailPolling) {
        previewNote = `<p class="hint hint-status" role="status">Generating thumbnail preview…</p>`;
      } else if (state.pollTimedOut) {
        previewNote = `<p class="hint">Thumbnail is still generating. Select the ticket again to refresh it.</p>`;
      } else {
        previewNote = `<p class="hint">No thumbnail preview available yet.</p>`;
      }
    }

    const replaceLabel = state.replaceOpen ? "Cancel replace" : "Replace file";
    const card = `
      <div class="attachment-card">
        <div class="attachment-preview">${preview}</div>
        <div class="attachment-info">
          <p class="attachment-name">${escapeHtml(attachment.filename)}</p>
          <p class="hint">${escapeHtml(CONTENT_TYPE_LABELS[attachment.content_type] || attachment.content_type)}</p>
          <div class="attachment-actions">
            <a class="btn btn-secondary btn-small" href="${escapeHtml(attachment.download_url)}" target="_blank" rel="noopener noreferrer">Download</a>
            ${state.uploadBusy ? "" : `<button type="button" class="btn btn-ghost btn-small" data-action="toggle-replace" aria-expanded="${state.replaceOpen}">${replaceLabel}</button>`}
          </div>
          ${previewNote}
        </div>
      </div>`;

    const form = state.replaceOpen ? uploadFormMarkup(true) : "";
    const uploadStatus = state.uploadMessage
      ? `<p class="hint hint-status" role="status">${escapeHtml(state.uploadMessage)}</p>`
      : "";
    const uploadError = state.uploadError
      ? `<div class="alert-error" role="alert">${escapeHtml(state.uploadError)}</div>`
      : "";
    return `${card}${form}${uploadStatus}${uploadError}`;
  }

  function detailMarkup(ticket) {
    const comments = Array.isArray(ticket.comments) ? ticket.comments : [];
    const statusErrorOutside = NEXT_STATUS[ticket.status] ? "" : (
      state.statusError ? `<div class="alert-error" role="alert">${escapeHtml(state.statusError)}</div>` : ""
    );
    const uploadStatus = ticket.attachment && state.uploadMessage
      ? ""
      : state.uploadMessage
        ? `<p class="hint hint-status" role="status">${escapeHtml(state.uploadMessage)}</p>`
        : "";
    const uploadError = ticket.attachment
      ? ""
      : state.uploadError
        ? `<div class="alert-error" role="alert">${escapeHtml(state.uploadError)}</div>`
        : "";
    return `
      <article class="ticket-detail" aria-labelledby="detail-title">
        <header class="detail-header">
          <div>
            <p class="eyebrow">Ticket #${ticket.id}</p>
            <h3 id="detail-title" class="detail-title">${escapeHtml(ticket.title)}</h3>
          </div>
          ${statusPill(ticket.status)}
        </header>

        <dl class="meta-grid">
          <div>
            <dt>Category</dt>
            <dd>${escapeHtml(CATEGORY_LABELS[ticket.category] || ticket.category)}</dd>
          </div>
          <div>
            <dt>Priority</dt>
            <dd>${priorityPill(ticket.priority)}</dd>
          </div>
          <div>
            <dt>Created</dt>
            <dd>${escapeHtml(formatDate(ticket.created_at))}</dd>
          </div>
          <div>
            <dt>Updated</dt>
            <dd>${escapeHtml(formatDate(ticket.updated_at))}</dd>
          </div>
        </dl>

        <section class="detail-section" aria-labelledby="description-heading">
          <h4 id="description-heading">Description</h4>
          <p class="description">${escapeMultiline(ticket.description)}</p>
        </section>

        <section class="detail-section" aria-labelledby="status-heading">
          <h4 id="status-heading">Status</h4>
          <div class="status-actions">${statusActionMarkup(ticket)}</div>
          ${statusErrorOutside}
        </section>

        <section class="detail-section" aria-labelledby="comments-heading">
          <h4 id="comments-heading">Comments <span class="count-badge">${comments.length}</span></h4>
          ${commentsMarkup(ticket)}
        </section>

        <section class="detail-section" aria-labelledby="attachment-heading">
          <h4 id="attachment-heading">Attachment</h4>
          ${attachmentMarkup(ticket)}
          ${uploadStatus}${uploadError}
        </section>
      </article>`;
  }

  function renderDetail() {
    const active = document.activeElement;
    const activeId = active && els.detailPanel.contains(active) ? active.id : null;
    let selectionStart = null;
    let selectionEnd = null;
    if (activeId === "comment-body" && typeof active.selectionStart === "number") {
      selectionStart = active.selectionStart;
      selectionEnd = active.selectionEnd;
    }

    let html;
    if (state.selectedId == null) {
      html = emptyDetailMarkup();
    } else if (state.detailLoading) {
      html = loadingMarkup(`Loading ticket #${state.selectedId}…`);
    } else if (state.detailError) {
      html = errorMarkup(`Could not load ticket: ${state.detailError}`, "retry-detail");
    } else if (!state.ticket) {
      html = emptyDetailMarkup();
    } else {
      html = detailMarkup(state.ticket);
    }
    els.detailPanel.innerHTML = html;

    if (state.focusComment) {
      state.focusComment = false;
      const commentBox = document.getElementById("comment-body");
      if (commentBox && !commentBox.disabled) {
        commentBox.focus();
        const length = commentBox.value.length;
        try {
          commentBox.setSelectionRange(length, length);
        } catch (error) {
          /* focus is enough */
        }
      }
      return;
    }
    if (activeId) {
      const restored = document.getElementById(activeId);
      if (restored && !restored.disabled) {
        restored.focus();
        if (selectionStart !== null && typeof restored.setSelectionRange === "function") {
          try {
            restored.setSelectionRange(selectionStart, selectionEnd ?? selectionStart);
          } catch (error) {
            /* focus is enough */
          }
        }
      }
    }
  }

  async function loadTicket(id) {
    const seq = ++state.detailSeq;
    state.detailLoading = true;
    state.detailError = null;
    renderDetail();
    try {
      const data = await api(`/api/tickets/${id}`);
      if (seq !== state.detailSeq || state.selectedId !== id) return;
      state.ticket = data;
    } catch (error) {
      if (seq !== state.detailSeq || state.selectedId !== id) return;
      state.detailError = error.message;
    } finally {
      if (seq === state.detailSeq && state.selectedId === id) {
        state.detailLoading = false;
        renderDetail();
      }
    }
  }

  function selectTicket(id) {
    if (state.selectedId !== id) {
      cancelThumbnailPoll();
      state.commentDraft = "";
      state.commentError = null;
      state.commentSubmitting = false;
      state.uploadBusy = false;
      state.uploadMessage = "";
      state.uploadError = null;
      state.replaceOpen = false;
      state.statusUpdating = false;
      state.statusError = null;
    }
    state.selectedId = id;
    state.ticket = null;
    renderTickets();
    loadTicket(id);
    if (window.matchMedia("(max-width: 1100px)").matches) {
      const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      els.detailCard.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
    }
  }

  async function advanceStatus() {
    if (!state.ticket || state.statusUpdating) return;
    const id = state.ticket.id;
    const next = NEXT_STATUS[state.ticket.status];
    if (!next) return;
    state.statusUpdating = true;
    state.statusError = null;
    renderDetail();
    try {
      const updated = await api(`/api/tickets/${id}/status`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: next }),
      });
      if (state.selectedId !== id) return;
      state.statusUpdating = false;
      state.ticket = { ...state.ticket, ...updated };
      renderDetail();
      loadTickets();
      loadDashboard();
    } catch (error) {
      if (state.selectedId !== id) return;
      state.statusUpdating = false;
      state.statusError = error.message;
      renderDetail();
    }
  }

  async function submitComment() {
    if (state.commentSubmitting || state.selectedId == null) return;
    const id = state.selectedId;
    const body = (state.commentDraft || "").trim();
    if (!body) {
      state.commentError = "Comment cannot be empty.";
      state.focusComment = true;
      renderDetail();
      return;
    }
    if (body.length > COMMENT_MAX_LENGTH) {
      state.commentError = `Comment must be ${COMMENT_MAX_LENGTH} characters or fewer.`;
      state.focusComment = true;
      renderDetail();
      return;
    }
    state.commentSubmitting = true;
    state.commentError = null;
    renderDetail();
    try {
      const comment = await api(`/api/tickets/${id}/comments`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body }),
      });
      if (state.selectedId !== id) return;
      state.commentSubmitting = false;
      state.commentDraft = "";
      state.focusComment = true;
      if (state.ticket) {
        const comments = Array.isArray(state.ticket.comments) ? state.ticket.comments.slice() : [];
        comments.push(comment);
        state.ticket = { ...state.ticket, comments };
      }
      renderDetail();
    } catch (error) {
      if (state.selectedId !== id) return;
      state.commentSubmitting = false;
      state.commentError = error.message;
      state.focusComment = true;
      renderDetail();
    }
  }

  function startThumbnailPoll(ticketId) {
    const token = ++state.pollToken;
    state.thumbnailPolling = true;
    state.pollTimedOut = false;
    renderDetail();
    void (async () => {
      const startedAt = Date.now();
      while (Date.now() - startedAt < THUMBNAIL_POLL_TIMEOUT_MS) {
        await delay(THUMBNAIL_POLL_INTERVAL_MS);
        if (token !== state.pollToken || state.selectedId !== ticketId) return;
        try {
          const data = await api(`/api/tickets/${ticketId}`);
          if (token !== state.pollToken || state.selectedId !== ticketId) return;
          state.ticket = data;
          if (data.attachment && data.attachment.thumbnail_url) {
            state.thumbnailPolling = false;
            state.pollTimedOut = false;
            renderDetail();
            return;
          }
        } catch (error) {
          if (token !== state.pollToken || state.selectedId !== ticketId) return;
          // Keep polling until the time budget runs out.
        }
      }
      if (token === state.pollToken && state.selectedId === ticketId) {
        state.thumbnailPolling = false;
        state.pollTimedOut = true;
        renderDetail();
      }
    })();
  }

  async function handleUpload() {
    if (state.uploadBusy || state.selectedId == null) return;
    const ticketId = state.selectedId;
    const fileInput = document.getElementById("attachment-file");
    const file = fileInput && fileInput.files && fileInput.files[0];
    if (!file) {
      state.uploadError = "Choose a file to upload first.";
      renderDetail();
      return;
    }
    if (!ALLOWED_TYPES.includes(file.type)) {
      state.uploadError = "Unsupported file type. Choose a PNG, JPEG, GIF, WebP image, or a PDF.";
      renderDetail();
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      state.uploadError = "File is too large. The maximum size is 10 MB.";
      renderDetail();
      return;
    }

    cancelThumbnailPoll();
    state.uploadBusy = true;
    state.uploadError = null;
    state.uploadMessage = "Requesting upload URL…";
    state.replaceOpen = false;
    renderDetail();

    try {
      const presign = await api(`/api/tickets/${ticketId}/attachment/presign`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, content_type: file.type }),
      });
      if (state.selectedId !== ticketId) return;

      state.uploadMessage = "Uploading file…";
      renderDetail();
      let putResponse;
      try {
        putResponse = await fetch(presign.upload_url, {
          method: presign.method || "PUT",
          headers: presign.headers || { "Content-Type": file.type },
          body: file,
        });
      } catch (error) {
        throw new Error("Could not upload the file to storage. Check your connection and try again.");
      }
      if (!putResponse.ok) {
        throw new Error(`Upload to storage failed (HTTP ${putResponse.status}).`);
      }
      if (state.selectedId !== ticketId) return;

      state.uploadMessage = "Upload complete. Refreshing ticket…";
      renderDetail();
      const updated = await api(`/api/tickets/${ticketId}`);
      if (state.selectedId !== ticketId) return;

      state.ticket = updated;
      state.uploadBusy = false;
      state.uploadMessage = "";
      state.uploadError = null;
      state.replaceOpen = false;
      renderDetail();

      const attachment = updated.attachment;
      if (file.type.startsWith("image/") && attachment && !attachment.thumbnail_url) {
        startThumbnailPoll(ticketId);
      }
    } catch (error) {
      if (state.selectedId !== ticketId) return;
      state.uploadBusy = false;
      state.uploadMessage = "";
      state.uploadError = error.message || "Upload failed.";
      renderDetail();
    }
  }

  // ---------- Create ticket ----------

  function renderCreateFeedback() {
    els.createSubmit.disabled = state.createSubmitting;
    els.createSubmit.textContent = state.createSubmitting ? "Creating…" : "Create ticket";
    els.createFeedback.innerHTML = state.createError
      ? `<div class="alert-error" role="alert">${escapeHtml(state.createError)}</div>`
      : state.createSubmitting
        ? `<span class="hint hint-status" role="status">Creating ticket…</span>`
        : "";
  }

  async function handleCreateSubmit(event) {
    event.preventDefault();
    if (state.createSubmitting) return;

    const title = els.ticketTitle.value.trim();
    const description = els.ticketDescription.value.trim();
    const category = els.ticketCategory.value;
    const priority = els.ticketPriority.value;

    if (!title) {
      state.createError = "Title is required.";
      renderCreateFeedback();
      els.ticketTitle.focus();
      return;
    }
    if (title.length > 200) {
      state.createError = "Title must be 200 characters or fewer.";
      renderCreateFeedback();
      els.ticketTitle.focus();
      return;
    }
    if (!description) {
      state.createError = "Description is required.";
      renderCreateFeedback();
      els.ticketDescription.focus();
      return;
    }
    if (!CATEGORIES.includes(category)) {
      state.createError = "Choose a valid category.";
      renderCreateFeedback();
      els.ticketCategory.focus();
      return;
    }
    if (!PRIORITIES.includes(priority)) {
      state.createError = "Choose a valid priority.";
      renderCreateFeedback();
      els.ticketPriority.focus();
      return;
    }

    state.createSubmitting = true;
    state.createError = null;
    renderCreateFeedback();
    try {
      const created = await api("/api/tickets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title, description, category, priority }),
      });
      state.createSubmitting = false;
      state.createError = null;
      els.createForm.reset();
      renderCreateFeedback();
      await Promise.all([loadTickets(), loadDashboard()]);
      selectTicket(created.id);
    } catch (error) {
      state.createSubmitting = false;
      state.createError = error.message || "Could not create ticket.";
      renderCreateFeedback();
    }
  }

  // ---------- Events ----------

  function bindEvents() {
    els.createForm.addEventListener("submit", (event) => {
      void handleCreateSubmit(event);
    });

    [els.filterStatus, els.filterPriority, els.filterCategory].forEach((select) => {
      select.addEventListener("change", () => {
        state.filters = {
          status: els.filterStatus.value,
          priority: els.filterPriority.value,
          category: els.filterCategory.value,
        };
        loadTickets();
      });
    });

    els.dashboardBody.addEventListener("click", (event) => {
      const trigger = event.target.closest("[data-action]");
      if (trigger && trigger.dataset.action === "retry-dashboard") {
        loadDashboard();
      }
    });

    els.ticketsRegion.addEventListener("click", (event) => {
      const trigger = event.target.closest("[data-action]");
      if (!trigger) return;
      const action = trigger.dataset.action;
      if (action === "retry-tickets") {
        loadTickets();
      } else if (action === "select-ticket") {
        const id = Number(trigger.dataset.id);
        if (Number.isInteger(id)) selectTicket(id);
      }
    });

    els.ticketsRegion.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const row = event.target.closest('tr[data-action="select-ticket"]');
      if (!row || event.target !== row) return;
      event.preventDefault();
      const id = Number(row.dataset.id);
      if (Number.isInteger(id)) selectTicket(id);
    });

    els.detailPanel.addEventListener("click", (event) => {
      const trigger = event.target.closest("[data-action]");
      if (!trigger) return;
      const action = trigger.dataset.action;
      if (action === "retry-detail") {
        if (state.selectedId != null) loadTicket(state.selectedId);
      } else if (action === "advance-status") {
        advanceStatus();
      } else if (action === "toggle-replace") {
        if (state.uploadBusy) return;
        state.replaceOpen = !state.replaceOpen;
        state.uploadError = null;
        renderDetail();
        if (state.replaceOpen) {
          const fileInput = document.getElementById("attachment-file");
          if (fileInput) fileInput.focus();
        }
      }
    });

    els.detailPanel.addEventListener("submit", (event) => {
      if (event.target.id === "comment-form") {
        event.preventDefault();
        submitComment();
      } else if (event.target.id === "upload-form") {
        event.preventDefault();
        handleUpload();
      }
    });

    els.detailPanel.addEventListener("input", (event) => {
      if (event.target.id === "comment-body") {
        state.commentDraft = event.target.value;
        if (state.commentError) {
          state.commentError = null;
          const form = document.getElementById("comment-form");
          const existing = form ? form.querySelector(".alert-error") : null;
          if (existing) existing.remove();
        }
      }
    });
  }

  function init() {
    bindEvents();
    renderDashboard();
    renderTickets();
    renderDetail();
    loadDashboard();
    loadTickets();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
