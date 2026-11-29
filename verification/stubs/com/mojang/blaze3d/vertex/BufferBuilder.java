package com.mojang.blaze3d.vertex;
import org.joml.Matrix3f;
import org.joml.Matrix4f;
public final class BufferBuilder implements VertexConsumer {
 private static UnsupportedOperationException unsupported() { return new UnsupportedOperationException("No GL/buffer operations in CPU bake probe"); }
 public static final class RenderedBuffer {}
 public BufferBuilder(int capacity) { throw unsupported(); }
 public void begin(VertexFormat.Mode mode,VertexFormat format) { throw unsupported(); }
 public RenderedBuffer end() { throw unsupported(); }
 public VertexConsumer vertex(double x,double y,double z) { throw unsupported(); }
 public VertexConsumer vertex(Matrix4f m,float x,float y,float z) { throw unsupported(); }
 public VertexConsumer color(float r,float g,float b,float a) { throw unsupported(); }
 public VertexConsumer uv(float u,float v) { throw unsupported(); }
 public VertexConsumer overlayCoords(int overlay) { throw unsupported(); }
 public VertexConsumer uv2(int light) { throw unsupported(); }
 public VertexConsumer normal(float x,float y,float z) { throw unsupported(); }
 public VertexConsumer normal(Matrix3f m,float x,float y,float z) { throw unsupported(); }
 public void endVertex() { throw unsupported(); }
}
