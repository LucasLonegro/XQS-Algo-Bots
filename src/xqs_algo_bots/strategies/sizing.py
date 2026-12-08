"""Sample the ABIDES order-size mixture without a simulator dependency."""

from random import Random


_COMPONENTS = range(0, 1100, 100)
_WEIGHTS = (0.2, 0.7, 0.06, 0.004, 0.0329, 0.001, 0.0006, 0.0004, 0.0005, 0.0003, 0.0003)


class OrderSizeSampler:
    def __init__(
        self,
        rng: Random,
        *,
        size: int | None = None,
        size_model: str = "rmsc04",
        min_size: int = 20,
        max_size: int = 50,
    ) -> None:
        if size_model not in {"rmsc04", "uniform"}:
            raise ValueError("size_model must be 'rmsc04' or 'uniform'")
        if size is not None and (type(size) is not int or size <= 0):
            raise ValueError("size must be a positive integer in shares")
        if type(min_size) is not int or type(max_size) is not int or not 1 <= min_size < max_size:
            raise ValueError("size bounds must be integers with 1 <= min_size < max_size")
        self.rng = rng
        self.fixed_size = size
        if size is None and size_model == "uniform":
            # The plain ABIDES agents draw their uniform size once at construction.
            self.fixed_size = rng.randrange(min_size, max_size)

    def sample(self) -> int:
        if self.fixed_size is not None:
            return self.fixed_size
        center = self.rng.choices(_COMPONENTS, weights=_WEIGHTS)[0]
        if center == 0:
            return round(self.rng.lognormvariate(2.9, 1.2))
        return round(self.rng.gauss(center, 0.15))
