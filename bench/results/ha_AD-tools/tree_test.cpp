#include "llama.h"
#include "ggml.h"
#include <cstdio>
#include <cstdlib>
#include <cmath>
#include <vector>
#include <array>
#include <algorithm>
#include <string>
#include <cstring>

static llama_model * model;
static const char * model_path = "/home/tweedge/models/LFM3-1.7B-QAD-Q4_0-embQ5_K.gguf";

static llama_context * make_ctx(uint32_t n_rs_seq, uint32_t n_batch = 1024, uint32_t n_ubatch = 256) {
    auto cparams = llama_context_default_params();
    cparams.n_ctx = 4096;
    cparams.n_batch = n_batch;
    cparams.n_ubatch = n_ubatch;
    cparams.n_seq_max = 1;
    cparams.n_rs_seq = n_rs_seq;
    cparams.n_threads = 6;
    cparams.n_threads_batch = 6;
    cparams.flash_attn_type = LLAMA_FLASH_ATTN_TYPE_ENABLED;
    cparams.type_k = GGML_TYPE_F16;
    cparams.type_v = GGML_TYPE_F16;
    cparams.no_perf = true;
    llama_context * ctx = llama_init_from_model(model, cparams);
    if (!ctx) { printf("ctx init failed\n"); exit(1); }
    return ctx;
}

static void add_batch(llama_context * ctx, const std::vector<llama_token> & toks, int n_out = 1, llama_pos p0 = 0) {
    llama_batch_ext * b = llama_batch_ext_init(ctx);
    for (size_t i = 0; i < toks.size(); i++) {
        int32_t idx = llama_batch_ext_add_token(b, 0, toks[i]);
        llama_pos p = p0 + (llama_pos) i;
        llama_batch_ext_set_pos(b, idx, &p);
        llama_batch_ext_set_output_logits(b, idx, (int) i >= (int) toks.size() - n_out);
    }
    if (llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, b) != 0) { printf("decode failed\n"); exit(1); }
    llama_batch_ext_free(b);
}

static void prefill(llama_context * ctx, const std::vector<llama_token> & toks, int n_out = 1) {
    add_batch(ctx, toks, n_out, 0);
}

static double maxdiff(const float * a, const float * b, int n) {
    double d = 0; double m = 0;
    for (int i = 0; i < n; i++) { d = std::max(d, (double) std::fabs(a[i]-b[i])); m = std::max(m, (double) std::fabs(a[i])); }
    return d / (m + 1e-9);
}

static int argmax(const float * a, int n) {
    int best = 0;
    for (int i = 1; i < n; i++) if (a[i] > a[best]) best = i;
    return best;
}

static void dump_prompt(std::vector<llama_token> & p, int n, llama_pos start) {
    p.resize(n);
    for (int i = 0; i < n; i++) p[i] = 100 + ((start + i) % 1000);
}

int main(int argc, char ** argv) {
    int prefix_len = argc > 1 ? atoi(argv[1]) : 700;
    int n_tree_nodes = argc > 2 ? atoi(argv[2]) : 7;
    int seed = argc > 3 ? atoi(argv[3]) : 1;
    srand(seed);
    llama_backend_init();
    auto mparams = llama_model_default_params();
    mparams.n_gpu_layers = 99;
    model = llama_model_load_from_file(model_path, mparams);
    if (!model) { printf("model load failed\n"); return 1; }
    const int n_vocab = llama_vocab_n_tokens(llama_model_get_vocab(model));

    std::vector<int32_t> parent(n_tree_nodes + 1);
    parent[0] = -1;
    parent[1] = 0;
    parent[2] = 0;
    for (int i = 3; i <= n_tree_nodes; i++) parent[i] = (i % 3 == 0) ? 1 : (i % 3 == 1 ? 2 : 3);

    std::vector<llama_token> prompt;
    dump_prompt(prompt, prefix_len, 0);
    llama_token anchor = 77;

    // Reference logits: run each root-to-node path linearly from a fresh context
    std::vector<std::vector<float>> ref_logits(n_tree_nodes + 1);
    for (int node = 0; node <= n_tree_nodes; node++) {
        std::vector<int> path;
        for (int cur = node; cur >= 0; cur = parent[cur]) path.push_back(cur);
        std::reverse(path.begin(), path.end());
        std::vector<llama_token> toks;
        for (int nd : path) toks.push_back(nd == 0 ? anchor : (llama_token)(anchor + nd));
        llama_context * c = make_ctx(n_tree_nodes > 0 ? n_tree_nodes : 1);
        prefill(c, prompt);
        add_batch(c, toks, (int) toks.size(), prefix_len);
        const float * lg = llama_get_logits_ith(c, (int32_t) toks.size() - 1);
        llama_synchronize(c);
        ref_logits[node].assign(lg, lg + n_vocab);
        llama_free(c);
    }

    // noise floor: decode path to node 3 in ONE linear batch vs single-row batch
    {
        std::vector<int> path;
        for (int cur = 3; cur >= 0; cur = parent[cur]) path.push_back(cur);
        std::reverse(path.begin(), path.end());
        std::vector<llama_token> toks;
        for (int nd : path) toks.push_back(nd == 0 ? anchor : (llama_token)(anchor + nd));
        std::vector<llama_token> toks_one = toks;
        llama_context * c = make_ctx(n_tree_nodes);
        prefill(c, prompt);
        add_batch(c, toks, (int) toks.size(), prefix_len);
        const float * lg1 = llama_get_logits_ith(c, (int32_t) toks.size() - 1);
        llama_synchronize(c);
        std::vector<float> l1(lg1, lg1 + n_vocab);
        llama_free(c);
        llama_context * c2 = make_ctx(n_tree_nodes);
        prefill(c2, prompt);
        for (size_t k = 0; k < toks_one.size(); k++) {
            std::vector<llama_token> one = { toks_one[k] };
            add_batch(c2, one, 1, prefix_len + (llama_pos) k);
        }
        const float * lg2 = llama_get_logits_ith(c2, 0);
        llama_synchronize(c2);
        double d = maxdiff(l1.data(), lg2, n_vocab);
        printf("noise floor (linear batch of %zu vs single-row): relmaxdiff %.3e\n", toks.size(), d);
        llama_free(c2);
    }

    // Tree context: prefill prompt, build tree batch with root=prefix_len rows 0..N
    llama_context * tree = make_ctx(n_tree_nodes);
    prefill(tree, prompt);
    llama_batch_ext * be = llama_batch_ext_init(tree);
    {
        int32_t idx = llama_batch_ext_add_token(be, 0, anchor);
        llama_pos p = prefix_len;
        llama_batch_ext_set_pos(be, idx, &p);
        llama_batch_ext_set_output_logits(be, idx, true);
        for (int nd = 1; nd <= n_tree_nodes; nd++) {
            idx = llama_batch_ext_add_token(be, 0, (llama_token)(anchor + nd));
            p = prefix_len + nd;
            llama_batch_ext_set_pos(be, idx, &p);
            llama_batch_ext_set_output_logits(be, idx, true);
        }
        for (int i = 0; i <= n_tree_nodes; i++) {
            if (!llama_batch_ext_set_parent(be, i, parent[i])) { printf("set_parent fail %d\n", i); return 1; }
        }
    }
    if (llama_process(tree, LLAMA_PROCESS_TYPE_DECODE, be) != 0) { printf("tree decode failed\n"); return 1; }
    llama_batch_ext_free(be);
    llama_synchronize(tree);
    double worst = 0;
    for (int nd = 0; nd <= n_tree_nodes; nd++) {
        const float * lg = llama_get_logits_ith(tree, nd);
        if (!lg) { printf("no logits row %d\n", nd); return 1; }
        double d = maxdiff(lg, ref_logits[nd].data(), n_vocab);
        int a = argmax(lg, n_vocab), b = argmax(ref_logits[nd].data(), n_vocab);
        printf("node %d: relmaxdiff %.3e argmax tree=%d ref=%d %s\n", nd, d, a, b, a == b ? "OK" : "MISMATCH");
        worst = std::max(worst, d);
    }

    // commit test: commit leaf 3, then decode one linear token; compare against ref path to node 3 + next token
    std::vector<int> depth(n_tree_nodes + 1, 0);
    for (int i = 1; i <= n_tree_nodes; i++) depth[i] = depth[parent[i]] + 1;
    llama_context * tree2 = make_ctx(n_tree_nodes);
    prefill(tree2, prompt);
    {
        llama_batch_ext * b2 = llama_batch_ext_init(tree2);
        int32_t idx = llama_batch_ext_add_token(b2, 0, anchor);
        llama_pos p = prefix_len;
        llama_batch_ext_set_pos(b2, idx, &p);
        llama_batch_ext_set_output_logits(b2, idx, true);
        for (int nd = 1; nd <= n_tree_nodes; nd++) {
            idx = llama_batch_ext_add_token(b2, 0, (llama_token)(anchor + nd));
            p = prefix_len + nd;
            llama_batch_ext_set_pos(b2, idx, &p);
            llama_batch_ext_set_output_logits(b2, idx, true);
        }
        for (int i = 0; i <= n_tree_nodes; i++) llama_batch_ext_set_parent(b2, i, parent[i]);
        if (llama_process(tree2, LLAMA_PROCESS_TYPE_DECODE, b2) != 0) { printf("tree2 decode failed\n"); return 1; }
        llama_batch_ext_free(b2);
    }
    int leaf = 3;
    if (llama_memory_seq_commit_path(tree2, 0, prefix_len + depth[leaf] + 1, leaf)) {
        printf("commit leaf %d (depth %d) ok\n", leaf, depth[leaf]);
        std::vector<int> path;
        for (int cur = leaf; cur >= 0; cur = parent[cur]) path.push_back(cur);
        std::reverse(path.begin(), path.end());
        std::vector<llama_token> toks;
        for (int nd : path) toks.push_back(nd == 0 ? anchor : (llama_token)(anchor + nd));
        toks.push_back(anchor + 9);

        llama_context * c = make_ctx(n_tree_nodes);
        prefill(c, prompt);
        add_batch(c, toks, (int) toks.size(), prefix_len);
        const float * rl = llama_get_logits_ith(c, (int32_t) toks.size() - 1);
        llama_synchronize(c);
        std::vector<float> ref3(rl, rl + n_vocab);

        llama_batch_ext * nb = llama_batch_ext_init(tree2);
        int32_t ni = llama_batch_ext_add_token(nb, 0, anchor + 9);
        llama_pos np = prefix_len + depth[leaf] + 1;
        llama_batch_ext_set_pos(nb, ni, &np);
        llama_batch_ext_set_output_logits(nb, ni, true);
        if (llama_process(tree2, LLAMA_PROCESS_TYPE_DECODE, nb) != 0) { printf("post-commit decode fail\n"); return 1; }
        llama_batch_ext_free(nb);
        llama_synchronize(tree2);
        const float * tl = llama_get_logits_ith(tree2, 0);
        double d = maxdiff(tl, ref3.data(), n_vocab);
        int a = argmax(tl, n_vocab), bb = argmax(ref3.data(), n_vocab);
        printf("post-commit: relmaxdiff %.3e argmax tree=%d ref=%d %s\n", d, a, bb, a == bb ? "OK" : "MISMATCH");
        // second tree round from the committed state (root = next position)
        llama_pos root2 = prefix_len + depth[leaf] + 2;
        std::vector<int> toks2 = toks; // already ends with anchor + 9
        toks2.push_back(anchor + 20);
        {
            llama_context * c3 = make_ctx(n_tree_nodes);
            prefill(c3, prompt);
            add_batch(c3, toks2, (int) toks2.size(), prefix_len);
            const float * rl2 = llama_get_logits_ith(c3, (int32_t) toks2.size() - 1);
            llama_synchronize(c3);
            std::vector<float> ref4(rl2, rl2 + n_vocab);
            llama_free(c3);
            // decode root2 child token as linear? decode alone: actually second tree with root only is linear.
            llama_batch_ext * nb2 = llama_batch_ext_init(tree2);
            int32_t ni2 = llama_batch_ext_add_token(nb2, 0, anchor + 20);
            llama_batch_ext_set_pos(nb2, ni2, &root2);
            llama_batch_ext_set_output_logits(nb2, ni2, true);
            if (llama_process(tree2, LLAMA_PROCESS_TYPE_DECODE, nb2) != 0) { printf("post-commit2 decode fail\n"); return 1; }
            llama_batch_ext_free(nb2);
            llama_synchronize(tree2);
            const float * tl2 = llama_get_logits_ith(tree2, 0);
            double d2 = maxdiff(tl2, ref4.data(), n_vocab);
            int a2 = argmax(tl2, n_vocab), b2 = argmax(ref4.data(), n_vocab);
            printf("post-commit2: relmaxdiff %.3e argmax tree=%d ref=%d %s\n", d2, a2, b2, a2 == b2 ? "OK" : "MISMATCH");
        }
        llama_free(c);
    } else {
        printf("commit failed!\n");
        return 1;
    }

    printf("SUMMARY worst_relative_maxdiff %.3e\n", worst);
    llama_free(tree);
    llama_free(tree2);
    llama_model_free(model);
    return 0;
}
