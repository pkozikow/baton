// Renders artifacts and refreshes live project evidence. Pages stay readable without it.
(function () {
  'use strict';

  function markdownRenderer() {
    if (typeof window.markdownit !== 'function') {
      return null;
    }
    // Raw HTML stays disabled: artifacts, board posts and saved reviews are untrusted text.
    const md = window.markdownit({ html: false, linkify: false, typographer: false });
    // Only relative references and http(s)/mailto links survive; markdown-it's default also admits data: images.
    md.validateLink = function (url) {
      const value = url.trim();
      return !/^[a-z][a-z0-9+.-]*:/i.test(value) || /^(https?|mailto):/i.test(value);
    };
    // An inline style attribute would violate the page's CSP, so table alignment becomes a class.
    for (const rule of ['th_open', 'td_open']) {
      md.renderer.rules[rule] = function (tokens, index, options, env, self) {
        const token = tokens[index];
        const style = token.attrGet('style');
        if (style !== null) {
          token.attrs = token.attrs.filter(function (attr) { return attr[0] !== 'style'; });
          const align = /text-align:\s*(left|right|center)/.exec(style);
          if (align) {
            token.attrJoin('class', 'align-' + align[1]);
          }
        }
        return self.renderToken(tokens, index, options);
      };
    }
    // Artifact files are never served raw and remote images are blocked, so images become links.
    md.renderer.rules.image = function (tokens, index, options, env, self) {
      const token = tokens[index];
      const source = token.attrGet('src') || '';
      const text = self.renderInlineAsText(token.children || [], options, env) || source;
      return '<a href="' + md.utils.escapeHtml(source) + '">[image: ' + md.utils.escapeHtml(text) + ']</a>';
    };
    return md;
  }

  function renderMarkdown() {
    const md = markdownRenderer();
    if (md === null) {
      return;
    }
    for (const source of document.querySelectorAll('pre[data-markdown]')) {
      const rendered = document.createElement('div');
      rendered.className = 'markdown';
      rendered.innerHTML = md.render(source.textContent);
      source.replaceWith(rendered);
    }
  }

  function loadScript(url) {
    return new Promise(function (resolve, reject) {
      const script = document.createElement('script');
      script.src = url;
      script.onload = resolve;
      script.onerror = function () { reject(new Error('Cannot load ' + url)); };
      document.head.appendChild(script);
    });
  }

  function diagramViewer(dialog) {
    const viewport = dialog.querySelector('.diagram-viewport');
    const canvas = dialog.querySelector('.diagram-canvas');
    const level = dialog.querySelector('output');
    let opener, width, height, zoom, fittedZoom;

    function setZoom(scale) {
      zoom = scale;
      canvas.style.width = (width * zoom) + 'px';
      canvas.style.height = (height * zoom) + 'px';
      level.value = Math.round(zoom * 100) + '%';
    }

    function fit() {
      // Offset dimensions include the space used by scrollbars at the old zoom.
      fittedZoom = Math.min(viewport.offsetWidth / width, viewport.offsetHeight / height, 2);
      setZoom(fittedZoom);
      viewport.scrollTo(0, 0);
    }

    function zoomBy(factor) {
      const next = Math.max(Math.min(fittedZoom, 0.25), Math.min(4, zoom * factor));
      if (next === zoom) {
        return;
      }
      const view = viewport.getBoundingClientRect();
      const old = canvas.getBoundingClientRect();
      const x = (view.left + viewport.clientWidth / 2 - old.left) / old.width;
      const y = (view.top + viewport.clientHeight / 2 - old.top) / old.height;
      setZoom(next);
      const resized = canvas.getBoundingClientRect();
      viewport.scrollBy(
        resized.left + x * resized.width - view.left - viewport.clientWidth / 2,
        resized.top + y * resized.height - view.top - viewport.clientHeight / 2,
      );
    }

    dialog.querySelector('[data-zoom="out"]').addEventListener('click', () => zoomBy(1 / 1.25));
    dialog.querySelector('[data-zoom="in"]').addEventListener('click', () => zoomBy(1.25));
    dialog.querySelector('[data-zoom="fit"]').addEventListener('click', fit);
    dialog.addEventListener('close', () => {
      opener.append(canvas.firstElementChild);
      opener.focus({ preventScroll: true });
    });

    return function open(button) {
      opener = button;
      const svg = button.querySelector('svg');
      const viewBox = svg.viewBox.baseVal;
      const bounds = svg.getBoundingClientRect();
      width = Math.max(1, viewBox.width || bounds.width);
      height = Math.max(1, viewBox.height || bounds.height);
      // Move the rendered SVG so its document-scoped IDs stay unique.
      canvas.append(svg);
      dialog.showModal();
      fit();
    };
  }

  async function renderDiagrams() {
    const url = document.body.dataset.mermaid;
    const blocks = Array.from(document.querySelectorAll('.markdown pre > code.language-mermaid'));
    if (blocks.length === 0) {
      return;
    }
    if (!url) {
      // The server marks pages with diagrams; a block it missed must not look like plain code.
      for (const code of blocks) {
        showDiagramError(code.parentElement, new Error('this page was not prepared for diagrams'));
      }
      return;
    }
    try {
      await loadScript(url);
    } catch (error) {
      for (const code of blocks) {
        showDiagramError(code.parentElement, error);
      }
      return;
    }
    const mermaid = window.mermaid;
    // strict sanitizes labels and drops click handlers. SVG text labels keep label HTML out of the DOM
    // entirely; diagrams may not change these settings.
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      suppressErrorRendering: true,
      htmlLabels: false,
      flowchart: { htmlLabels: false },
      secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges',
        'dompurifyConfig', 'htmlLabels', 'flowchart'],
    });
    const openDiagram = diagramViewer(document.getElementById('diagram-viewer'));
    let index = 0;
    for (const code of blocks) {
      const id = 'baton-mermaid-' + index++;
      const pre = code.parentElement;
      try {
        const result = await mermaid.render(id, code.textContent);
        const preview = document.createElement('button');
        preview.type = 'button';
        preview.className = 'mermaid-diagram';
        preview.setAttribute('aria-label', 'View diagram ' + index + ' full screen');
        preview.setAttribute('aria-haspopup', 'dialog');
        preview.innerHTML = result.svg;
        const label = document.createElement('span');
        label.textContent = 'View full screen';
        preview.prepend(label);
        preview.addEventListener('click', () => openDiagram(preview));
        pre.replaceWith(preview);
      } catch (error) {
        const leftover = document.getElementById('d' + id);
        if (leftover) {
          leftover.remove();
        }
        showDiagramError(pre, error);
      }
    }
  }

  function showDiagramError(pre, error) {
    const note = document.createElement('p');
    note.className = 'error diagram-error';
    note.textContent = 'Diagram not rendered: ' + (error && error.message ? error.message : String(error));
    pre.after(note);
  }

  function loadPullRequests() {
    for (const holder of document.querySelectorAll('[data-pull-requests]')) {
      holder.textContent = 'Looking up pull requests…';
      fetch(holder.dataset.pullRequests)
        .then(function (response) {
          if (!response.ok) {
            throw new Error('HTTP ' + response.status);
          }
          return response.text();
        })
        .then(function (fragment) { holder.innerHTML = fragment; })
        .catch(function () { holder.textContent = 'Pull requests unavailable.'; });
    }
  }

  function refreshDashboard() {
    const dashboard = document.querySelector('[data-attention]');
    if (!dashboard) {
      return;
    }
    const status = document.getElementById('dashboard-status');
    const heading = document.getElementById('dashboard-title');
    let timer, inFlight, lastUpdate;
    let refreshOnReturn = false;

    function expand(button, open) {
      button.setAttribute('aria-expanded', String(open));
      button.closest('tr').nextElementSibling.hidden = !open;
    }

    dashboard.addEventListener('click', event => {
      const button = event.target.closest('button[aria-controls]');
      if (button) {
        expand(button, button.getAttribute('aria-expanded') !== 'true');
      }
    });

    function schedule() {
      clearTimeout(timer);
      timer = setTimeout(refresh, document.hidden ? 60000 : 15000);
    }

    async function refresh() {
      if (inFlight) {
        return;
      }
      clearTimeout(timer);
      const controller = new AbortController();
      inFlight = controller;
      const timeout = setTimeout(() => controller.abort(), 8000);
      try {
        const response = await fetch(dashboard.dataset.attention, { signal: controller.signal });
        if (!response.ok) {
          throw new Error('HTTP ' + response.status);
        }
        const template = document.createElement('template');
        template.innerHTML = await response.text();
        const observed = template.content.querySelector('time[data-observed]');
        if (!observed || controller.signal.aborted || inFlight !== controller) {
          throw new Error('Dashboard fragment unavailable');
        }
        const expanded = new Set(Array.from(dashboard.querySelectorAll('button[aria-expanded="true"]'),
          button => button.getAttribute('aria-controls')));
        for (const button of template.content.querySelectorAll('button[aria-controls]')) {
          if (expanded.has(button.getAttribute('aria-controls'))) {
            expand(button, true);
          }
        }
        const active = document.activeElement;
        if (dashboard.contains(active)) {
          const slot = active.closest('[data-slot]')?.dataset.slot;
          const controls = Array.from(template.content.querySelectorAll('a, button'));
          const key = active.matches('button') ? 'aria-controls' : 'href';
          const next = controls.find(link =>
            link.getAttribute(key) === active.getAttribute(key) &&
            link.closest('[data-slot]')?.dataset.slot === slot);
          dashboard.replaceChildren(template.content);
          (next || heading).focus({ preventScroll: true });
        } else {
          dashboard.replaceChildren(template.content);
        }
        lastUpdate = observed.textContent;
        status.textContent = '';
      } catch (error) {
        status.textContent = lastUpdate ? 'Showing stale results from ' + lastUpdate + '.' : 'Live dashboard unavailable.';
      } finally {
        clearTimeout(timeout);
        inFlight = null;
        if (refreshOnReturn && !document.hidden) {
          refreshOnReturn = false;
          refresh();
        } else {
          schedule();
        }
      }
    }

    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        refreshOnReturn = false;
        schedule();
      } else if (inFlight) {
        refreshOnReturn = true;
      } else {
        refresh();
      }
    });
    refresh();
  }

  renderMarkdown();
  loadPullRequests();
  refreshDashboard();
  renderDiagrams();
})();
