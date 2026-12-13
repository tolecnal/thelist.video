// Phone & desktop camera barcode scanner for /collection/ (strict CSP & Alpine CSP safe).
// Supports both Android Chrome (native BarcodeDetector) and iOS Safari / Firefox (self-hosted ZXing).
(function () {
  "use strict";

  var BARCODE_RE = /^[0-9]{8,14}$/;
  var SCAN_INTERVAL_MS = 180;

  function isValidGs1(digits) {
    if (!BARCODE_RE.test(digits)) return false;
    var len = digits.length;
    if (len !== 8 && len !== 12 && len !== 13 && len !== 14) return false;
    var sum = 0;
    var pos = 0;
    for (var i = len - 2; i >= 0; i--) {
      var n = digits.charCodeAt(i) - 48;
      sum += pos % 2 === 0 ? n * 3 : n;
      pos += 1;
    }
    var expected = (10 - (sum % 10)) % 10;
    return expected === digits.charCodeAt(len - 1) - 48;
  }

  function buildZxingReader() {
    if (!window.ZXing || !window.ZXing.MultiFormatReader) return null;
    var hints = new Map();
    var formats = [
      window.ZXing.BarcodeFormat.EAN_13,
      window.ZXing.BarcodeFormat.UPC_A,
      window.ZXing.BarcodeFormat.EAN_8,
      window.ZXing.BarcodeFormat.UPC_E,
    ];
    hints.set(window.ZXing.DecodeHintType.POSSIBLE_FORMATS, formats);
    hints.set(window.ZXing.DecodeHintType.TRY_HARDER, true);
    var reader = new window.ZXing.MultiFormatReader();
    reader.setHints(hints);
    return reader;
  }

  function decodeCanvasWithZxing(reader, canvas) {
    if (!reader || !window.ZXing) return null;
    try {
      var luminance = new window.ZXing.HTMLCanvasElementLuminanceSource(canvas);
      var bitmap = new window.ZXing.BinaryBitmap(new window.ZXing.HybridBinarizer(luminance));
      var result = reader.decode(bitmap);
      return result && typeof result.getText === "function" ? result.getText() : null;
    } catch (err) {
      return null;
    } finally {
      if (typeof reader.reset === "function") reader.reset();
    }
  }

  function register() {
    window.Alpine.data("barcodeScanner", function () {
      return {
        scanning: false,
        starting: false,
        torchSupported: false,
        torchOn: false,
        status: "",
        error: "",
        engineLabel: "",
        _stream: null,
        _timer: null,
        _busy: false,
        _detector: null,
        _zxing: null,
        _lastCode: "",
        _streak: 0,
        _onHide: null,

        init: function () {
          var self = this;
          this._onHide = function () {
            if (document.hidden && self.scanning) {
              self.stop();
            }
          };
          document.addEventListener("visibilitychange", this._onHide);
          window.addEventListener("pagehide", function () {
            self.stop();
          });
        },

        get isIdle() {
          return !this.scanning && !this.starting;
        },

        get torchLabel() {
          return this.torchOn ? "Flash off" : "Flash on";
        },

        start: function () {
          var self = this;
          if (this.scanning || this.starting) return;
          this.error = "";
          this.status = "Starting camera…";
          this._lastCode = "";
          this._streak = 0;

          if (!window.isSecureContext) {
            this.status = "";
            this.error = "Camera scanning requires HTTPS. You can still type the barcode below.";
            return;
          }
          if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
            this.status = "";
            this.error = "This browser does not support camera access. Enter the barcode manually below.";
            return;
          }

          this.starting = true;
          // Request camera permission synchronously inside the tap handler (iOS Safari
          // requires getUserMedia to be invoked directly from the user gesture).
          var streamPromise = navigator.mediaDevices
            .getUserMedia({
              video: {
                facingMode: { ideal: "environment" },
                width: { ideal: 1280 },
                height: { ideal: 720 },
              },
              audio: false,
            })
            .catch(function (err) {
              var errName = err && err.name ? err.name : "";
              if (errName === "OverconstrainedError" || errName === "ConstraintNotSatisfiedError") {
                return navigator.mediaDevices.getUserMedia({ video: true, audio: false });
              }
              throw err;
            });
          var decoderPromise = this._initDecoder();

          Promise.all([streamPromise, decoderPromise])
            .then(function (results) {
              var stream = results[0];
              self._stream = stream;
              var video = self.$refs.video;
              if (!video) {
                self.stop();
                return;
              }
              // Reveal the video container before calling video.play() so iOS Safari does
              // not stall or reject playback on a display:none element.
              self.starting = false;
              self.scanning = true;
              video.srcObject = stream;
              video.setAttribute("playsinline", "true");
              video.muted = true;
              var beginPlay = function () {
                return Promise.resolve(video.play()).then(
                  function () {
                    self.status = "Point your camera at the DVD or Blu-ray barcode…";
                    self._checkTorch();
                    self._scheduleNext();
                  },
                  function () {
                    self.stop();
                    self.error = "Camera preview could not start. Tap 'Scan with camera' to try again, or enter the barcode manually.";
                  }
                );
              };
              if (typeof self.$nextTick === "function") {
                return new Promise(function (resolve, reject) {
                  self.$nextTick(function () {
                    beginPlay().then(resolve, reject);
                  });
                });
              }
              return beginPlay();
            })
            .catch(function (err) {
              self.stop();
              var name = err && err.name ? err.name : "";
              var msg = err && err.message ? String(err.message) : "";
              if (name === "NotAllowedError" || name === "PermissionDeniedError") {
                if (msg.toLowerCase().indexOf("system") !== -1) {
                  self.error =
                    "Camera access is blocked by your operating system. On macOS, enable your browser under System Settings → Privacy & Security → Camera (then restart the browser), or enter the barcode manually.";
                } else if (msg.toLowerCase().indexOf("dismiss") !== -1) {
                  self.error = "Camera prompt was dismissed. Tap 'Scan with camera' to try again, or enter the barcode manually.";
                } else {
                  self.error =
                    "Camera permission was denied. Check both your browser site permissions and OS Privacy & Security → Camera settings (or reload the page), or enter the barcode manually.";
                }
              } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
                self.error = "No camera was found on this device. Enter the barcode manually below.";
              } else if (name === "NotReadableError" || name === "TrackStartError") {
                self.error = "Camera is in use by another app. Close it and try again, or enter the barcode manually.";
              } else {
                self.error = "Could not start the camera. Enter the barcode manually below.";
              }
            });
        },

        _initDecoder: function () {
          var self = this;
          this._detector = null;
          this._zxing = null;
          if ("BarcodeDetector" in window && typeof window.BarcodeDetector.getSupportedFormats === "function") {
            return window.BarcodeDetector.getSupportedFormats()
              .then(function (supported) {
                var wanted = ["ean_13", "upc_a", "ean_8", "upc_e"].filter(function (f) {
                  return supported.indexOf(f) !== -1;
                });
                if (wanted.length > 0) {
                  self._detector = new window.BarcodeDetector({ formats: wanted });
                  self.engineLabel = "Native scanner";
                  return;
                }
                self._zxing = buildZxingReader();
                self.engineLabel = "Browser scanner";
              })
              .catch(function () {
                self._zxing = buildZxingReader();
                self.engineLabel = "Browser scanner";
              });
          }
          this._zxing = buildZxingReader();
          this.engineLabel = "Browser scanner";
          return Promise.resolve();
        },

        _checkTorch: function () {
          this.torchSupported = false;
          this.torchOn = false;
          if (!this._stream) return;
          var tracks = this._stream.getVideoTracks();
          if (!tracks.length || typeof tracks[0].getCapabilities !== "function") return;
          try {
            var caps = tracks[0].getCapabilities();
            if (caps && caps.torch) {
              this.torchSupported = true;
            }
          } catch (e) {
            this.torchSupported = false;
          }
        },

        toggleTorch: function () {
          if (!this._stream || !this.torchSupported) return;
          var tracks = this._stream.getVideoTracks();
          if (!tracks.length) return;
          var next = !this.torchOn;
          var self = this;
          tracks[0]
            .applyConstraints({ advanced: [{ torch: next }] })
            .then(function () {
              self.torchOn = next;
            })
            .catch(function () {
              self.torchSupported = false;
            });
        },

        _scheduleNext: function () {
          var self = this;
          if (!this.scanning) return;
          this._timer = window.setTimeout(function () {
            self._scanFrame();
          }, SCAN_INTERVAL_MS);
        },

        _scanFrame: function () {
          var self = this;
          if (!this.scanning || this._busy) return;
          var video = this.$refs.video;
          if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
            this._scheduleNext();
            return;
          }

          this._busy = true;
          if (this._detector) {
            this._detector
              .detect(video)
              .then(function (codes) {
                self._busy = false;
                if (codes && codes.length) {
                  for (var i = 0; i < codes.length; i++) {
                    var raw = (codes[i].rawValue || "").replace(/[\s-]+/g, "");
                    if (self._handleCandidate(raw)) return;
                  }
                }
                self._scheduleNext();
              })
              .catch(function () {
                self._busy = false;
                // Fall back to ZXing if native detector fails on a frame.
                if (!self._zxing) {
                  self._zxing = buildZxingReader();
                  self.engineLabel = "Browser scanner";
                }
                self._detector = null;
                self._scheduleNext();
              });
            return;
          }

          var canvas = this.$refs.canvas;
          if (canvas && this._zxing) {
            var vw = video.videoWidth;
            var vh = video.videoHeight;
            // Crop central horizontal band (where 1D retail barcodes sit) for speed & accuracy on iOS.
            var cropW = Math.min(vw, 960);
            var cropH = Math.round(vh * 0.55);
            var sx = Math.round((vw - cropW) / 2);
            var sy = Math.round((vh - cropH) / 2);
            canvas.width = cropW;
            canvas.height = cropH;
            var ctx = canvas.getContext("2d", { willReadFrequently: true });
            if (ctx) {
              ctx.drawImage(video, sx, sy, cropW, cropH, 0, 0, cropW, cropH);
              var decoded = decodeCanvasWithZxing(this._zxing, canvas);
              if (decoded) {
                var clean = String(decoded).replace(/[\s-]+/g, "");
                this._busy = false;
                if (this._handleCandidate(clean)) return;
                this._scheduleNext();
                return;
              }
            }
          }
          this._busy = false;
          this._scheduleNext();
        },

        _handleCandidate: function (digits) {
          if (!isValidGs1(digits)) return false;
          if (digits === this._lastCode) {
            this._streak += 1;
          } else {
            this._lastCode = digits;
            this._streak = 1;
          }
          if (this._streak < 2) {
            return false;
          }
          // Confirmed on 2 consecutive reads: stop camera and trigger HTMX lookup.
          this.stop();
          this.status = "Scanned barcode " + digits + " — looking up movie…";
          if (navigator.vibrate) {
            try {
              navigator.vibrate(40);
            } catch (e) {}
          }
          if (this.$refs.input) {
            this.$refs.input.value = digits;
          }
          if (this.$refs.form && window.htmx) {
            window.htmx.trigger(this.$refs.form, "submit");
          } else if (this.$refs.form) {
            this.$refs.form.submit();
          }
          return true;
        },

        stop: function () {
          if (this._timer) {
            window.clearTimeout(this._timer);
            this._timer = null;
          }
          this._busy = false;
          this.scanning = false;
          this.starting = false;
          this.torchSupported = false;
          this.torchOn = false;
          if (this._stream) {
            var tracks = this._stream.getTracks();
            for (var i = 0; i < tracks.length; i++) {
              tracks[i].stop();
            }
            this._stream = null;
          }
          if (this.$refs.video) {
            this.$refs.video.srcObject = null;
          }
        },
      };
    });
  }

  if (window.Alpine) {
    register();
  } else {
    document.addEventListener("alpine:init", register);
  }
})();
