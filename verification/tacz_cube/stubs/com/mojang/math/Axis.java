package com.mojang.math;
import org.joml.Quaternionf;
/** MC Axis is an interface; three unit axes are enough for BedrockPart. */
public interface Axis {
    Quaternionf m_252961_(float angle);
    Axis f_252529_ = angle -> new Quaternionf().rotationAxis(angle, 1, 0, 0);
    Axis f_252436_ = angle -> new Quaternionf().rotationAxis(angle, 0, 1, 0);
    Axis f_252403_ = angle -> new Quaternionf().rotationAxis(angle, 0, 0, 1);
}
