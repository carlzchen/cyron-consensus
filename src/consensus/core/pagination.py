"""Uniform list responses: ?page=&size= -> {items, total, page, size}."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from fastapi import Query
from pydantic import BaseModel

T = TypeVar("T")


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    size: int


@dataclass(frozen=True)
class PageParams:
    page: int
    size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


def page_params(page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)) -> PageParams:
    return PageParams(page=page, size=size)
