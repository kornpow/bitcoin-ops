#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include "miner_sha256.h"
int main(int argc, char **argv) { @autoreleasepool {
    if(argc<2) return 1;
    unsigned char head[76],target[32];
    if(fread(head,1,76,stdin)!=76 || strlen(argv[1])!=64) return 1;
    for(int i=0;i<32;i++){unsigned v;if(sscanf(argv[1]+2*i,"%2x",&v)!=1)return 1;target[i]=v;}
    id<MTLDevice> gpu=MTLCreateSystemDefaultDevice();
    if(!gpu){fprintf(stderr,"No Metal device available\n");return 1;}
    NSError *error=nil;
    NSString *path=[[[NSProcessInfo processInfo] arguments][0] stringByDeletingLastPathComponent];
    NSString *src=[NSString stringWithContentsOfFile:[path stringByAppendingPathComponent:@"miner_grind.metal"] encoding:NSUTF8StringEncoding error:&error];
    id<MTLLibrary> lib=[gpu newLibraryWithSource:src options:nil error:&error];
    if(!lib){fprintf(stderr,"%s\n",error.description.UTF8String);return 1;}
    id<MTLComputePipelineState> pipeline=[gpu newComputePipelineStateWithFunction:[lib newFunctionWithName:@"grind"] error:&error];
    if(!pipeline){fprintf(stderr,"%s\n",error.description.UTF8String);return 1;}
    id<MTLCommandQueue> queue=[gpu newCommandQueue];
    id<MTLBuffer> h=[gpu newBufferWithBytes:head length:76 options:MTLResourceStorageModeShared];
    id<MTLBuffer> t=[gpu newBufferWithBytes:target length:32 options:MTLResourceStorageModeShared];
    id<MTLBuffer> r=[gpu newBufferWithLength:8 options:MTLResourceStorageModeShared];
    uint32_t midstate[8]; memcpy(midstate,IV,sizeof(midstate)); sha256_compress(midstate,head);
    uint32_t start=argc>2?(uint32_t)strtoul(argv[2],NULL,10):0;
    uint64_t count=argc>3?strtoull(argv[3],NULL,10):0x100000000ULL;
    for(uint64_t done=0;done<count;){
        uint32_t batch=(uint32_t)MIN(1048576ULL,count-done),base=start+(uint32_t)done;
        memset(r.contents,0,8);
        id<MTLCommandBuffer> cmd=[queue commandBuffer];
        id<MTLComputeCommandEncoder> enc=[cmd computeCommandEncoder];
        [enc setComputePipelineState:pipeline];
        [enc setBuffer:h offset:0 atIndex:0];[enc setBuffer:t offset:0 atIndex:1];[enc setBuffer:r offset:0 atIndex:2];
        [enc setBytes:&base length:4 atIndex:3];
        [enc setBytes:midstate length:32 atIndex:4];
        [enc dispatchThreads:MTLSizeMake(batch,1,1) threadsPerThreadgroup:MTLSizeMake(MIN(256,pipeline.maxTotalThreadsPerThreadgroup),1,1)];
        [enc endEncoding];[cmd commit];[cmd waitUntilCompleted];
        if(cmd.status==MTLCommandBufferStatusError){fprintf(stderr,"%s\n",cmd.error.description.UTF8String);return 1;}
        uint32_t *result=(uint32_t *)r.contents;
        if(result[0]){printf("%u\n",result[1]);return 0;}
        done+=batch;
    }
    return 2;
}}
