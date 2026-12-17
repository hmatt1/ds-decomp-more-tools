/* Stands in for the original source, which you would not have. make_target.py compiles it to build/target.bin, the
 * "ROM". The demo then finds this code again from draft.c. */

void mix_samples(short *out, const short *in, int count, int volume) {
    int i;
    for (i = 0; i < count; i++) {
        int scaled = (in[i] * volume) >> 8;
        int sum = out[i] + scaled;
        if (sum > 0x7fff) {
            sum = 0x7fff;
        } else if (sum < -0x8000) {
            sum = -0x8000;
        }
        out[i] = sum;
    }
}
