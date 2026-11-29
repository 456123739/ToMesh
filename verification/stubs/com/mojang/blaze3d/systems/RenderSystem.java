package com.mojang.blaze3d.systems;
import org.joml.Matrix4f;
import net.minecraft.client.renderer.ShaderInstance;
public final class RenderSystem {
 public static Matrix4f getProjectionMatrix() { throw new UnsupportedOperationException("No RenderSystem/GL in CPU bake probe"); }
 public static ShaderInstance getShader() { throw new UnsupportedOperationException("No RenderSystem/GL in CPU bake probe"); }
}
