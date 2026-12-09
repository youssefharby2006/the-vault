// The upload page and its dropzone were removed on 2026-09-15. What is left is
// the file validation and formatting the chat composer and the proposal page
// still use when a file is attached to a message.
export {
  validateFile,
  formatBytes,
  MAX_FILE_LABEL,
  SUPPORTED_FORMATS,
  type RejectedFile,
} from "./upload-config";
