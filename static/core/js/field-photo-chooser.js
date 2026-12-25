/* The chosen photograph, kept in step with what was chosen.
 *
 * Wagtail's snippet chooser draws a title and nothing else. This adds the picture: read it out
 * of the DOM when the page loads, write it back whenever a new photograph is picked. The same
 * shape as Wagtail's own ImageChooser, which cannot be reused directly because it is bound to
 * the image chooser's modal. */
(function () {
  'use strict';
  if (!window.SnippetChooser) { return; }

  class FieldPhotoChooser extends window.SnippetChooser {
    initHTMLElements(id) {
      super.initHTMLElements(id);
      this.previewImage = this.chooserElement.querySelector('[data-chooser-image]');
    }

    getStateFromHTML() {
      const state = super.getStateFromHTML();
      if (state && this.previewImage) {
        state.preview = { url: this.previewImage.getAttribute('src') };
      }
      return state;
    }

    renderState(state) {
      super.renderState(state);
      if (!this.previewImage) { return; }
      const preview = state.preview || {};
      // A photograph with no rendition leaves the element in place but empty, rather than
      // showing the one chosen before it.
      this.previewImage.setAttribute('src', preview.url || '');
      if (preview.width) {
        this.previewImage.setAttribute('width', preview.width);
        this.previewImage.setAttribute('height', preview.height);
      }
    }
  }

  window.FieldPhotoChooser = FieldPhotoChooser;
})();
