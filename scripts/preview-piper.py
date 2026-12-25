"""Offline check for the fixed PiPER demo. No device access or SDK imports."""

from dataclasses import dataclass, replace
from decimal import Decimal


@dataclass(frozen=True)
class Pose:
    """All fields are integer millidegrees, as reported by the controller."""
    base: int
    shoulder: int
    elbow: int
    wrist_1: int
    wrist_2: int
    wrist_3: int

    def __post_init__(self):
        if any(type(value) is not int for value in vars(self).values()):
            raise TypeError("Expected a snapshot in integer millidegrees")


def preview(start: Pose, *, shoulder_elbow_settled: bool):
    """Illustrate the sequence assuming a simulated acknowledgment of zero."""
    neutral = replace(start, shoulder=0, elbow=0)
    yield "shoulder and elbow", neutral
    if not shoulder_elbow_settled:
        return
    swing = int(Decimal("1.8") * 1000)
    yield "base only", replace(neutral, base=start.base + swing)
    yield "return", neutral


if __name__ == "__main__":
    # Previously observed samples. Never use an archived pose to drive a robot.
    samples = {
        "before test": Pose(-504, -2298, 2007, 52182, 1090, -63475),
        "after reset": Pose(-503, -2467, 2439, 52188, 1525, -63459),
    }
    for name, start in samples.items():
        steps = list(preview(start, shoulder_elbow_settled=True))
        assert list(preview(start, shoulder_elbow_settled=False)) == steps[:1]
        assert [p.base - start.base for _, p in steps] == [0, 1800, 0]
        assert steps[0][1] == steps[-1][1]
        for _, p in steps:
            assert p.shoulder == p.elbow == 0
            assert (p.wrist_1, p.wrist_2, p.wrist_3) == (start.wrist_1, start.wrist_2, start.wrist_3)
        print(f"SIMULATION ({name}) | shoulder/elbow 0° | J1 +1.8° and back | wrists unchanged")
    print("Without a simulated zero confirmation, no base turn is produced.")
