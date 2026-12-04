import { MODEL, MODEL_OPTIONS } from './search.mjs';

let extractor;
self.addEventListener('message', async ({ data }) => {
  try {
    if (!extractor) {
      const { env, pipeline } = await import('./runtime/transformers.min.js');
      env.allowLocalModels = true;
      env.allowRemoteModels = false;
      env.localModelPath = new URL('./models/', import.meta.url).href;
      const runtime = new URL('./runtime/', import.meta.url);
      env.backends.onnx.wasm.wasmPaths = runtime.href;
      const response = await fetch(new URL('ort-wasm-simd-threaded.jsep.wasm', runtime));
      if (!response.ok) throw new Error('로컬 추론 런타임을 불러올 수 없습니다.');
      env.backends.onnx.wasm.wasmBinary = await response.arrayBuffer();
      env.backends.onnx.wasm.numThreads = 1;
      extractor = await pipeline('feature-extraction', MODEL, {
        ...MODEL_OPTIONS,
        device: 'wasm',
        local_files_only: true,
        progress_callback: (progress) => {
          if (progress.status === 'progress' && progress.file === 'onnx/model_quantized.onnx') {
            self.postMessage({ progress: Math.floor(progress.progress) });
          }
        },
      });
    }

    const result = await extractor(`query: ${data.query}`, { pooling: 'mean', normalize: true });
    self.postMessage({ vector: result.data }, [result.data.buffer]);
  } catch (error) {
    self.postMessage({ error: String(error) });
  }
});
