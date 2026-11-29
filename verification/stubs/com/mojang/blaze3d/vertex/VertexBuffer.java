package com.mojang.blaze3d.vertex;
import org.joml.Matrix4f;
import net.minecraft.client.renderer.ShaderInstance;
public final class VertexBuffer implements AutoCloseable {
 public enum Usage { STATIC }
 private static UnsupportedOperationException unsupported() { return new UnsupportedOperationException("No VBO/GL in CPU bake probe"); }
 public VertexBuffer(Usage usage) { throw unsupported(); }
 public void bind() { throw unsupported(); }
 public void upload(BufferBuilder.RenderedBuffer buffer) { throw unsupported(); }
 public static void unbind() { throw unsupported(); }
 public void drawWithShader(Matrix4f model,Matrix4f projection,ShaderInstance shader) { throw unsupported(); }
 public void close() { throw unsupported(); }
}
