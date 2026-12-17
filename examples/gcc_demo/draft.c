/* A first draft: it does the same as the original, but compiles to other instructions. */
#define SAMPLE_MAX 0x7fff
#define SAMPLE_MIN OLD_SAMPLE_MIN

void mix_samples(short *out, const short *in, int count, int volume) {
    /* body: begin */
    while (count-- > 0) {
        long long sum = *out + ((*in++ * volume) >> 8);
        *out++ = sum > SAMPLE_MAX ? SAMPLE_MAX : sum < SAMPLE_MIN ? SAMPLE_MIN : sum;
    }
    /* body: end */
}
