
#include <metal_stdlib>
using namespace metal;
constant uint K[64] = {
0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};

#define ROR(x,n) (((x) >> (n)) | ((x) << (32-(n))))

void sha256_compress(thread uint *s, thread const uchar *block) {
    uint w[64], a,b,c,d,e,f,g,h,t1,t2;
    for (int i = 0; i < 16; i++)
        w[i] = ((uint)block[i*4]<<24)|((uint)block[i*4+1]<<16)|((uint)block[i*4+2]<<8)|block[i*4+3];
    for (int i = 16; i < 64; i++) {
        uint s0 = ROR(w[i-15],7) ^ ROR(w[i-15],18) ^ (w[i-15] >> 3);
        uint s1 = ROR(w[i-2],17) ^ ROR(w[i-2],19) ^ (w[i-2] >> 10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    a=s[0];b=s[1];c=s[2];d=s[3];e=s[4];f=s[5];g=s[6];h=s[7];
    for (int i = 0; i < 64; i++) {
        uint S1 = ROR(e,6) ^ ROR(e,11) ^ ROR(e,25);
        uint ch = (e & f) ^ (~e & g);
        t1 = h + S1 + ch + K[i] + w[i];
        uint S0 = ROR(a,2) ^ ROR(a,13) ^ ROR(a,22);
        uint maj = (a & b) ^ (a & c) ^ (b & c);
        t2 = S0 + maj;
        h=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
    }
    s[0]+=a;s[1]+=b;s[2]+=c;s[3]+=d;s[4]+=e;s[5]+=f;s[6]+=g;s[7]+=h;
}

constant uint IV[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
                               0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};


kernel void grind(device const uchar *head [[buffer(0)]],
                  device const uchar *target [[buffer(1)]],
                  device atomic_uint *result [[buffer(2)]],
                  constant uint &start [[buffer(3)]], constant uint *midstate [[buffer(4)]], uint id [[thread_position_in_grid]]) {
    uint nonce = start + id;
    uchar second[64] = {}, outer[64] = {}, digest[32];
    uint state[8];
    for(uint i=0;i<8;i++) state[i]=midstate[i];
    for(uint i=0;i<12;i++) second[i]=head[64+i];
    for(uint i=0;i<4;i++) second[12+i]=(nonce>>(8*i))&255;
    second[16]=128; second[62]=2; second[63]=128;
    sha256_compress(state,second);
    for(uint i=0;i<8;i++) for(uint j=0;j<4;j++) outer[i*4+j]=(state[i]>>(24-8*j))&255;
    outer[32]=128; outer[62]=1;
    for(uint i=0;i<8;i++) state[i]=IV[i];
    sha256_compress(state,outer);
    for(uint i=0;i<8;i++) for(uint j=0;j<4;j++) digest[i*4+j]=(state[i]>>(24-8*j))&255;
    bool valid=true;
    for(int i=31;i>=0;i--) { if(digest[i]<target[i]) break; if(digest[i]>target[i]) {valid=false;break;} }
    if(valid) { atomic_store_explicit(result+1,nonce,memory_order_relaxed); atomic_store_explicit(result,1u,memory_order_relaxed); }
}
