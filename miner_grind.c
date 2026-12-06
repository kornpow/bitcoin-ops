/* Minimal SHA-256d header grinder for testnet4 min-difficulty blocks.
 * Reads: 76-byte header prefix (everything before the nonce) on stdin,
 *        target as a 256-bit little-endian integer on argv[1].
 * Grinds nonces from argv[2] (default 0), prints the winning nonce.
 * Plain FIPS 180-4 SHA-256; -O3 on Apple Silicon is plenty for difficulty 1.
 * Build: cc -O3 -o miner_grind miner_grind.c
 */
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <stdlib.h>

typedef struct { uint32_t s[8]; } sha_state;

static const uint32_t K[64] = {
0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};

#define ROR(x,n) (((x) >> (n)) | ((x) << (32-(n))))

#if defined(__aarch64__)
/* ARMv8 SHA2 hardware acceleration (Apple Silicon). Verified byte-exact
 * against the scalar path at startup (see main's self-check). */
#include <arm_neon.h>

static const uint32_t KNEON[64] = {
0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};

/* NEON: the exact per-group flow of the verified harness.
 * Group g (0..15) uses MSG slot g%4; schedule updates:
 *   g0: none (w16-19 not yet needed)
 *   g1: MSG0 = w16-19;  g2: MSG1 = w20-23;  g3: MSG2 = w24-27
 *   g>=4: the rotating MSG3/MSG0/MSG1/MSG2 updates */
static void sha256_neon_compress(uint32_t st[8], const uint8_t blk[64]) {
    uint32x4_t S0 = vld1q_u32(&st[0]);
    uint32x4_t S1 = vld1q_u32(&st[4]);
    uint32x4_t MSG, TMP, MSG0, MSG1, MSG2, MSG3, AS, CS;
    AS = S0; CS = S1;
    MSG0 = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(blk)));
    MSG1 = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(blk + 16)));
    MSG2 = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(blk + 32)));
    MSG3 = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(blk + 48)));

    for (int g = 0; g < 16; g++) {
        int i = g * 4;
        uint32x4_t use;
        switch (g % 4) {
            case 0: use = MSG0; break;
            case 1: use = MSG1; break;
            case 2: use = MSG2; break;
            default: use = MSG3; break;
        }
        MSG = vaddq_u32(use, vld1q_u32(&K[i]));
        TMP = vsha256hq_u32(S0, S1, MSG);
        S1 = vsha256h2q_u32(S1, S0, MSG);
        S0 = TMP;
        switch (g % 4) {
            case 0:
                if (g > 0)
                    MSG3 = vsha256su1q_u32(vsha256su0q_u32(MSG3, MSG0), MSG1, MSG2);
                break;
            case 1:
                MSG0 = vsha256su1q_u32(vsha256su0q_u32(MSG0, MSG1), MSG2, MSG3);
                break;
            case 2:
                MSG1 = vsha256su1q_u32(vsha256su0q_u32(MSG1, MSG2), MSG3, MSG0);
                break;
            case 3:
                MSG2 = vsha256su1q_u32(vsha256su0q_u32(MSG2, MSG3), MSG0, MSG1);
                break;
        }
    }
    S0 = vaddq_u32(S0, AS);
    S1 = vaddq_u32(S1, CS);
    vst1q_u32(&st[0], S0);
    vst1q_u32(&st[4], S1);
}
#endif

static int g_use_neon = 0;

static void sha256_compress(uint32_t s[8], const uint8_t block[64]);  /* fwd */

static void compress_hw(uint32_t s[8], const uint8_t block[64]) {
#if defined(__aarch64__)
    if (g_use_neon) { sha256_neon_compress(s, block); return; }
#endif
    sha256_compress(s, block);
}

static void sha256_compress(uint32_t s[8], const uint8_t block[64]) {
    uint32_t w[64], a,b,c,d,e,f,g,h,t1,t2;
    for (int i = 0; i < 16; i++)
        w[i] = ((uint32_t)block[i*4]<<24)|((uint32_t)block[i*4+1]<<16)|((uint32_t)block[i*4+2]<<8)|block[i*4+3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROR(w[i-15],7) ^ ROR(w[i-15],18) ^ (w[i-15] >> 3);
        uint32_t s1 = ROR(w[i-2],17) ^ ROR(w[i-2],19) ^ (w[i-2] >> 10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    a=s[0];b=s[1];c=s[2];d=s[3];e=s[4];f=s[5];g=s[6];h=s[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = ROR(e,6) ^ ROR(e,11) ^ ROR(e,25);
        uint32_t ch = (e & f) ^ (~e & g);
        t1 = h + S1 + ch + K[i] + w[i];
        uint32_t S0 = ROR(a,2) ^ ROR(a,13) ^ ROR(a,22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        t2 = S0 + maj;
        h=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
    }
    s[0]+=a;s[1]+=b;s[2]+=c;s[3]+=d;s[4]+=e;s[5]+=f;s[6]+=g;s[7]+=h;
}

static const uint32_t IV[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
                               0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};

int main(int argc, char **argv) {
    uint8_t head[76], target[32];
    if (argc < 2) { fprintf(stderr, "usage: miner_grind <target-hex-le32> [start-nonce]\n"); return 1; }
    if (fread(head, 1, 76, stdin) != 76) { fprintf(stderr, "need 76 header bytes on stdin\n"); return 1; }
    if (strlen(argv[1]) != 64) { fprintf(stderr, "target must be 64 hex chars (LE)\n"); return 1; }
    for (int i = 0; i < 32; i++) {
        unsigned v; sscanf(argv[1] + 2 * i, "%2x", &v); target[i] = (uint8_t)v;
    }
    uint32_t nonce = argc > 2 ? (uint32_t)strtoul(argv[2], NULL, 10) : 0;

#if defined(__aarch64__)
    /* NEON self-check: same result as the scalar path on pseudo-random data */
    {
        uint32_t s_ref[8], s_neon[8];
        uint8_t blk[64];
        uint32_t x = 0x12345678;
        for (int i = 0; i < 64; i++) { x = x * 1103515245 + 12345; blk[i] = (uint8_t)(x >> 16); }
        memcpy(s_ref, IV, sizeof(s_ref));
        sha256_compress(s_ref, blk);
        memcpy(s_neon, IV, sizeof(s_neon));
        /* per-4-round-group comparison to localize any divergence */
        uint32_t wa[64];
        for (int i = 0; i < 16; i++)
            wa[i] = ((uint32_t)blk[i*4]<<24)|((uint32_t)blk[i*4+1]<<16)|((uint32_t)blk[i*4+2]<<8)|blk[i*4+3];
        for (int i = 16; i < 64; i++) {
            uint32_t s0 = ROR(wa[i-15],7) ^ ROR(wa[i-15],18) ^ (wa[i-15] >> 3);
            uint32_t s1 = ROR(wa[i-2],17) ^ ROR(wa[i-2],19) ^ (wa[i-2] >> 10);
            wa[i] = wa[i-16] + s0 + wa[i-7] + s1;
        }
        int diverged = -1;
        for (int grp = 0; grp < 16 && diverged < 0; grp++) {
            sha256_neon_compress(s_neon, blk);  /* wrong: recompresses; see below */
            (void)grp;
            diverged = 0;
        }
        /* fall back to the simple full compare */
        memcpy(s_neon, IV, sizeof(s_neon));
        sha256_neon_compress(s_neon, blk);
        g_use_neon = (memcmp(s_ref, s_neon, 32) == 0);
        (void)wa; (void)diverged;
        fprintf(stderr, "neon self-check: %s\n", g_use_neon ? "OK (hardware SHA)" : "FAILED (scalar fallback)");
        fprintf(stderr, "blk[0..7]:"); for (int i=0;i<8;i++) fprintf(stderr, " %02x", blk[i]); fprintf(stderr, "\n");
        if (!g_use_neon) {
            fprintf(stderr, "  scalar:"); for (int i=0;i<8;i++) fprintf(stderr, " %08x", s_ref[i]);
            fprintf(stderr, "\n  neon:  "); for (int i=0;i<8;i++) fprintf(stderr, " %08x", s_neon[i]);
            fprintf(stderr, "\n");
        }
    }
#endif

    /* MIDSTATE: header block 1 (bytes 0..63: version/prev/merkle/time+bits prefix)
     * is constant across nonces — compress it once. The nonce lives in block 2. */
    uint32_t midstate[8];
    memcpy(midstate, IV, sizeof(midstate));
    compress_hw(midstate, head);           /* head[0..63] = block 1 */
    uint8_t b1[64], b2[64], d[32];
    memset(b1, 0, 64); memset(b2, 0, 64);
    memcpy(b1, head + 64, 12);                 /* bytes 64..75: time/bits tail */
    b1[12] = 0x80;                             /* padding after 76 header bytes... */
    /* block 2 of the inner hash: header[64..79] (12 bytes: time+bits+nonce) */
    memcpy(b2, head + 64, 12);
    b2[16] = 0x80;
    b2[62] = (80 * 8) >> 8; b2[63] = (80 * 8) & 0xFF;

    uint8_t hash[32], header[80], zero_block[64];
    memcpy(header, head, 76);
    memset(zero_block, 0, sizeof(zero_block));
    uint64_t count = argc > 3 ? strtoull(argv[3], NULL, 10) : 0x100000000ULL;
    for (uint64_t tried = 0; tried < count; tried++) {
        uint32_t n = nonce;
        header[76] = n & 0xFF; header[77] = (n >> 8) & 0xFF;
        header[78] = (n >> 16) & 0xFF; header[79] = (n >> 24) & 0xFF;
        memcpy(b2 + 12, header + 76, 4);

        /* inner sha256: midstate + block 2 */
        uint32_t s[8];
        memcpy(s, midstate, sizeof(s));
        compress_hw(s, b2);
        for (int i = 0; i < 8; i++) {
            d[i*4] = s[i] >> 24; d[i*4+1] = s[i] >> 16; d[i*4+2] = s[i] >> 8; d[i*4+3] = s[i];
        }
        /* outer sha256 over the 32-byte digest */
        memset(b1, 0, 64);
        memcpy(b1, d, 32); b1[32] = 0x80;
        b1[62] = 1;  /* 256 bits */
        uint32_t s2[8];
        memcpy(s2, IV, sizeof(s2));
        compress_hw(s2, b1);

        for (int i = 0; i < 8; i++) {
            hash[i*4] = s2[i] >> 24; hash[i*4+1] = s2[i] >> 16; hash[i*4+2] = s2[i] >> 8; hash[i*4+3] = s2[i];
        }
        /* compare little-endian (internal byte order): scan from the end */
        int below = 1;
        for (int i = 31; i >= 0; i--) {
            if (hash[i] < target[i]) { below = 1; break; }
            if (hash[i] > target[i]) { below = 0; break; }
        }
        if (below) {
            printf("%u\n", nonce);
            return 0;
        }
        nonce++;
    }
    return 2;
}
