import type {VideoFrame} from './video.mjs';

export interface ReaderOptions {
    /** Reject this operation on abort. A dispatched decode may advance the cursor. */
    signal?: AbortSignal;
}

export class AsyncVideoReader {
    private constructor();
    /** Copy a complete clip into a new worker with its own in-memory filesystem. */
    static open(bytes: Uint8Array, options?: ReaderOptions): Promise<AsyncVideoReader>;
    /** Position the next read by zero-based presentation index. */
    seek(index: number, options?: ReaderOptions): Promise<void>;
    /** Read the next owned frame in order, or null at end of stream. */
    read(options?: ReaderOptions): Promise<VideoFrame | null>;
    /** Seek and read. A newer readAt rejects earlier pending previews with AbortError. */
    readAt(index: number, options?: ReaderOptions): Promise<VideoFrame | null>;
    /** Reject outstanding requests and stop the worker. Safe to call again. */
    close(): Promise<void>;
}
