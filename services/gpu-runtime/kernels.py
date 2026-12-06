"""Built-in audited kernel; never accepts caller-supplied PTX."""
VECTOR_ADD = b"""
.version 6.0
.target sm_50
.address_size 64
.visible .entry vector_add(
    .param .u64 a, .param .u64 b, .param .u64 out, .param .u32 n
) {
    .reg .pred %p;
    .reg .b32 %r<6>;
    .reg .b64 %rd<8>;
    .reg .f32 %f<4>;
    ld.param.u32 %r4, [n];
    mov.u32 %r0, %ctaid.x;
    mov.u32 %r1, %ntid.x;
    mov.u32 %r2, %tid.x;
    mad.lo.u32 %r3, %r0, %r1, %r2;
    setp.ge.u32 %p, %r3, %r4;
    @%p bra DONE;
    mul.wide.u32 %rd0, %r3, 4;
    ld.param.u64 %rd1, [a];
    ld.param.u64 %rd2, [b];
    ld.param.u64 %rd3, [out];
    add.u64 %rd4, %rd1, %rd0;
    add.u64 %rd5, %rd2, %rd0;
    add.u64 %rd6, %rd3, %rd0;
    ld.global.f32 %f0, [%rd4];
    ld.global.f32 %f1, [%rd5];
    add.f32 %f2, %f0, %f1;
    st.global.f32 [%rd6], %f2;
DONE:
    ret;
}
"""
