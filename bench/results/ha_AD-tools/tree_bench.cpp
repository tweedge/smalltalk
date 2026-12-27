#include "llama.h"
#include "ggml.h"
#include <cuda_runtime.h>
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <chrono>
#include <algorithm>
#include <string>
#include <cstring>

static llama_model * model;
static const char * model_path = "/home/tweedge/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf";

int main(int argc, char ** argv) {
    int prefill = argc > 1 ? atoi(argv[1]) : 2048;
    int n_tok   = argc > 2 ? atoi(argv[2]) : 8;
    int batches = argc > 3 ? atoi(argv[3]) : 40;
    int reps    = argc > 4 ? atoi(argv[4]) : 3;
    int tree    = argc > 5 ? atoi(argv[5]) : 0;
    int rseq    = argc > 6 ? atoi(argv[6]) : 7;
    llama_backend_init();
    auto mparams = llama_model_default_params();
    mparams.n_gpu_layers = 99;
    model = llama_model_load_from_file(model_path, mparams);
    if (!model) { printf("model load failed\n"); return 1; }
    auto cparams = llama_context_default_params();
    cparams.n_ctx = 16384;
    cparams.n_batch = 1024;
    cparams.n_ubatch = 256;
    cparams.n_seq_max = 1;
    cparams.n_threads = 6;
    cparams.n_threads_batch = 6;
    cparams.flash_attn_type = LLAMA_FLASH_ATTN_TYPE_ENABLED;
    cparams.type_k = GGML_TYPE_F16;
    cparams.type_v = GGML_TYPE_F16;
    cparams.n_rs_seq = rseq;
    cparams.no_perf = true;
    llama_context * ctx = llama_init_from_model(model, cparams);
    if (!ctx) { printf("ctx init failed\n"); return 1; }

    auto prefill_at = [&](llama_pos pos, int n) {
        for (int off = 0; off < n; off += 256) {
            int chunk = std::min(256, n - off);
            llama_batch_ext * b = llama_batch_ext_init(ctx);
            for (int i = 0; i < chunk; i++) {
                int32_t idx = llama_batch_ext_add_token(b, 0, 100 + ((pos + off + i) % 1000));
                llama_pos p = pos + off + i;
                llama_batch_ext_set_pos(b, idx, &p);
                llama_batch_ext_set_output_logits(b, idx, false);
            }
            if (llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, b) != 0) { printf("prefill decode failed\n"); exit(1); }
            llama_batch_ext_free(b);
        }
    };
    llama_pos pos = 0;
    prefill_at(pos, prefill); pos += prefill;

    std::vector<int32_t> parent(n_tok);
    parent[0] = -1;
    const char * pmode = getenv("PARENT_MODE");
    for (int i = 1; i < n_tok; i++) {
        if (pmode && strcmp(pmode, "star") == 0) parent[i] = 0;
        else if (pmode && strcmp(pmode, "chain") == 0) parent[i] = i - 1;
        else parent[i] = i / 2;
    }

    auto decode_at = [&](llama_pos p) -> double {
        llama_batch_ext * b = llama_batch_ext_init(ctx);
        for (int i = 0; i < n_tok; i++) {
            int32_t idx = llama_batch_ext_add_token(b, 0, 100 + ((p + i) % 1000));
            llama_pos pp = p + i;
            llama_batch_ext_set_pos(b, idx, &pp);
            llama_batch_ext_set_output_logits(b, idx, true);
        }
        if (tree) {
            for (int i = 0; i < n_tok; i++) llama_batch_ext_set_parent(b, i, parent[i]);
        }
        auto t0 = std::chrono::steady_clock::now();
        int rc = llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, b);
        auto t1 = std::chrono::steady_clock::now();
        cudaDeviceSynchronize();
        auto t2 = std::chrono::steady_clock::now();
        llama_batch_ext_free(b);
        if (rc != 0) { printf("decode failed rc=%d pos=%d\n", rc, (int)p); exit(1); }
        int depth = 0;
        if (tree) {
            int leaf = n_tok - 1;
            for (int cur = leaf; parent[cur] >= 0; cur = parent[cur]) depth++;
            if (!llama_memory_seq_commit_path(ctx, 0, p + depth + 1, leaf)) {
                printf("commit failed\n"); exit(1);
            }
            // next root position is leaf logical position + 1 = p + depth
        }
        return std::chrono::duration<double, std::milli>(t2 - t0).count();
    };

    int step = n_tok;
    if (tree) {
        int depth = 0;
        for (int cur = n_tok - 1; parent[cur] >= 0; cur = parent[cur]) depth++;
        step = depth + 1;
    }
    for (int i = 0; i < 5; i++) { double t = decode_at(pos); pos += step; (void)t; }
    std::vector<double> all;
    for (int r = 0; r < reps; r++) {
        double sum = 0; int n = 0;
        for (int i = 0; i < batches; i++) {
            if (pos + n_tok + 4 > 16000) {
                llama_memory_clear(llama_get_memory(ctx), true);
                pos = 0; prefill_at(pos, prefill); pos += prefill;
            }
            sum += decode_at(pos); pos += step; n++;
        }
        all.push_back(sum / n);
    }
    std::sort(all.begin(), all.end());
    llama_perf_context_data pd = llama_perf_context(ctx);
    printf("prefill=%d n_tok=%d tree=%d rseq=%d: min %.3f med %.3f max %.3f ms/decode | reused=%d reallocs=%d/%d\n",
           prefill, n_tok, tree, rseq, all.front(), all[all.size()/2], all.back(),
           (int) pd.n_reused, (int) pd.n_reallocs_same, (int) pd.n_reallocs_diff);
    return 0;
}
