"""Optional B-module ranking policy; shared contracts remain unchanged."""
from dataclasses import dataclass

PRESETS = {
    'classic': (40,35,0,15,10),
    'balanced': (30,25,15,15,15),
    'salary': (20,15,40,15,10),
    'location': (20,15,10,40,15),
    'skills': (25,45,10,10,10),
    'role': (50,20,10,10,10),
    'experience': (25,20,10,10,35),
}

@dataclass(frozen=True)
class MatchingPolicy:
    mode: str = 'classic'
    weights: tuple[int, ...] = PRESETS['classic']
    preferred_area: str = ''
    target_salary: int | None = None

    def __post_init__(self):
        if len(self.weights) != 5 or any(type(x) is not int or x < 0 for x in self.weights) or sum(self.weights) != 100:
            raise ValueError('Five nonnegative integer weights must sum to 100.')
        if self.target_salary is not None and self.target_salary <= 0:
            raise ValueError('Target salary must be positive.')

    def validate_minimum(self, minimum):
        if minimum is not None and self.target_salary is not None and self.target_salary < minimum:
            raise ValueError(f"Target salary must be at least your minimum acceptable salary (SGD {minimum}).")

    @classmethod
    def preset(cls, mode, **kwargs):
        if mode not in PRESETS:
            raise ValueError('Unknown ranking mode: ' + mode)
        return cls(mode, PRESETS[mode], **kwargs)
