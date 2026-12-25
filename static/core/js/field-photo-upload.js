/* Uploading a stack of photographs into an album.
 *
 * One request per file. Thirty files in one request is one timeout away from losing all
 * thirty, gives nothing to show progress against, and leaves no way to retry the four that
 * failed without re-sending the twenty-six that did not. So they go one after another and
 * this keeps the score.
 *
 * A photograph that has uploaded is finished with: its id is already in the form and its
 * entry is marked done, so a retry skips it. Nothing is ever uploaded twice.
 *
 * Events are delegated from the document rather than bound on load, because the chooser
 * modal's body arrives by AJAX and may be replaced while it is open. There is nothing to
 * initialise and nothing to tear down.
 */
(function () {
  'use strict';

  var states = new WeakMap();

  function token() {
    if (window.crypto && window.crypto.randomUUID) { return window.crypto.randomUUID(); }
    return 'u' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  function stateOf(container) {
    if (!states.has(container)) {
      states.set(container, {
        entries: [],
        running: false,
        // One run of the uploader. Each file gets its own id within it, and keeps that id
        // across its retries, so the server can tell a retry from a second upload.
        session: token(),
      });
    }
    return states.get(container);
  }

  function label(container, name) {
    return container.dataset['label' + name] || name;
  }

  // ---------------------------------------------------------------- drawing
  function draw(container) {
    var state = stateOf(container);
    var list = container.querySelector('[data-upload-list]');
    var done = 0, failed = 0;

    list.textContent = '';
    state.entries.forEach(function (entry) {
      if (entry.state === 'done') { done += 1; }
      if (entry.state === 'failed') { failed += 1; }

      var row = document.createElement('li');
      row.className = 'field-photo-upload__row field-photo-upload__row--' + entry.state;

      var name = document.createElement('span');
      name.className = 'field-photo-upload__name';
      name.textContent = entry.file.name;
      row.appendChild(name);

      var says = document.createElement('span');
      says.className = 'field-photo-upload__state';
      if (entry.state === 'uploading') {
        says.textContent = label(container, 'Uploading') +
          ' ' + Math.round((entry.progress || 0) * 100) + '%';
      } else if (entry.state === 'done') {
        says.textContent = label(container, 'Added');
      } else if (entry.state === 'failed') {
        says.textContent = entry.error || label(container, 'Failed');
      } else {
        says.textContent = label(container, 'Waiting');
      }
      row.appendChild(says);
      list.appendChild(row);
      // Thirty rows do not fit, and the one worth watching is the one in flight.
      if (entry.state === 'uploading') { entry.row = row; }
    });

    state.entries.forEach(function (entry) {
      if (entry.state === 'uploading' && entry.row && entry.row.scrollIntoView) {
        entry.row.scrollIntoView({ block: 'nearest' });
      }
    });

    var summary = container.querySelector('[data-upload-summary]');
    if (state.entries.length === 0) {
      summary.textContent = '';
    } else {
      summary.textContent = (container.dataset.labelSummary || '{done} of {total} uploaded')
        .replace('{done}', done)
        .replace('{total}', state.entries.length)
        .replace('{failed}', failed);
    }

    var retry = container.querySelector('[data-upload-retry]');
    retry.hidden = !(failed > 0 && !state.running);

    var submit = container.querySelector('[data-upload-submit]');
    submit.disabled = state.running || done === 0;

    var input = container.querySelector('[data-upload-input]');
    input.disabled = state.running;
  }

  // ---------------------------------------------------------------- one file
  function send(container, entry) {
    return new Promise(function (resolve) {
      var request = new XMLHttpRequest();
      request.open('POST', container.dataset.uploadUrl, true);
      request.setRequestHeader('X-Field-Photo-Upload', '1');
      request.setRequestHeader('X-CSRFToken', container.dataset.csrf);

      request.upload.onprogress = function (event) {
        if (event.lengthComputable) {
          entry.progress = event.loaded / event.total;
          draw(container);
        }
      };
      request.onload = function () {
        var answer = null;
        try { answer = JSON.parse(request.responseText); } catch (e) { answer = null; }
        if (request.status >= 200 && request.status < 300 && answer && answer.ok) {
          resolve({ ok: true, result: answer.result });
        } else {
          resolve({
            ok: false,
            error: (answer && answer.error) || label(container, 'Failed'),
          });
        }
      };
      // A dropped connection, which is the ordinary way thirty photographs from a phone go
      // wrong. It is a failure of this file and not of the batch.
      request.onerror = function () {
        resolve({ ok: false, error: label(container, 'NoConnection') });
      };
      request.onabort = request.onerror;

      var payload = new FormData();
      payload.append('field-photo-upload-file', entry.file);
      payload.append('field-photo-upload-alt_en', '');
      payload.append('field-photo-upload-alt_ar', '');
      payload.append('field-photo-upload-upload_session', stateOf(container).session);
      payload.append('field-photo-upload-upload_id', entry.uploadId);
      request.send(payload);
    });
  }

  function rememberAll(container) {
    /* Written out in the order the files were chosen, every time, rather than appended as
     * each one finishes. Otherwise a file that failed and was retried would arrive at the
     * end of the album instead of where it was picked. */
    var holder = container.querySelector('[data-upload-ids]');
    holder.textContent = '';
    stateOf(container).entries.forEach(function (entry) {
      if (entry.state !== 'done') { return; }
      var field = document.createElement('input');
      field.type = 'hidden';
      field.name = 'id';
      field.value = entry.id;
      holder.appendChild(field);
    });
  }

  // ---------------------------------------------------------------- the queue
  function run(container) {
    var state = stateOf(container);
    if (state.running) { return Promise.resolve(); }
    state.running = true;
    draw(container);

    var pending = state.entries.filter(function (entry) {
      return entry.state === 'waiting';
    });

    return pending.reduce(function (chain, entry) {
      return chain.then(function () {
        entry.state = 'uploading';
        entry.progress = 0;
        draw(container);
        return send(container, entry).then(function (answer) {
          if (answer.ok) {
            entry.state = 'done';
            entry.id = answer.result.id;
            rememberAll(container);
          } else {
            entry.state = 'failed';
            entry.error = answer.error;
          }
          draw(container);
        });
      });
    }, Promise.resolve()).then(function () {
      state.running = false;
      draw(container);
      // The list has been following the upload and is sitting at the bottom. What the person
      // needs to see now is the first thing that went wrong, not the last thing that worked.
      var firstFailure = container.querySelector('.field-photo-upload__row--failed');
      if (firstFailure && firstFailure.scrollIntoView) {
        firstFailure.scrollIntoView({ block: 'nearest' });
      }
    });
  }

  // ---------------------------------------------------------------- events
  document.addEventListener('change', function (event) {
    var input = event.target.closest && event.target.closest('[data-upload-input]');
    if (!input) { return; }
    var container = input.closest('[data-field-photo-upload]');
    if (!container) { return; }
    var state = stateOf(container);
    Array.prototype.forEach.call(input.files, function (file) {
      state.entries.push({
        file: file,
        state: 'waiting',
        progress: 0,
        // Fixed now and kept through every retry of this file, which is what lets the
        // server recognise a second attempt at the same thing.
        uploadId: token(),
      });
    });
    input.value = '';            // so choosing the same file again still counts as a change
    run(container);
  });

  document.addEventListener('click', function (event) {
    var button = event.target.closest && event.target.closest('[data-upload-retry]');
    if (!button) { return; }
    event.preventDefault();
    var container = button.closest('[data-field-photo-upload]');
    if (!container) { return; }
    // Only the failures. The ones that worked keep their state and their hidden input, so
    // they are neither re-sent nor added to the album twice.
    stateOf(container).entries.forEach(function (entry) {
      if (entry.state === 'failed') { entry.state = 'waiting'; entry.error = null; }
    });
    run(container);
  });
})();
