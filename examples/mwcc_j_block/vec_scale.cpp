// The part of a game function that j2.py works on, cut down to a unit of its own: a contact's impulse is the
// surface normal (with 1.0 added to its y) times a scalar, in 20.12 fixed point.
typedef int fx32;
typedef long long s64;
typedef unsigned long long u64;
typedef unsigned int u32;
#define FX32_SHIFT 12
#define FX32_ONE 0x1000

struct Vec {
    fx32 x, y, z;
    Vec() {}
    Vec(fx32 x_, fx32 y_, fx32 z_) : x(x_), y(y_), z(z_) {}
};

struct Body {
    Vec impulse;
    void addImpulse(const Vec& n, fx32 j);
};

void Body::addImpulse(const Vec& n, fx32 j) {
    // J: begin
    s64 px = (s64)n.x * j;
    s64 py = (s64)(n.y + FX32_ONE) * j;
    s64 pz = (s64)n.z * j;
    Vec J((fx32)((px + 0x800) >> FX32_SHIFT), (fx32)((py + 0x800) >> FX32_SHIFT), (fx32)((pz + 0x800) >> FX32_SHIFT));
    // J: end
    impulse.x += J.x;
    impulse.y += J.y;
    impulse.z += J.z;
}
