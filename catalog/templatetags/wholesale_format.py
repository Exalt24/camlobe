from django import template

from catalog.wholesale.economics import money

register = template.Library()


@register.filter
def dollars(cents):
    return "" if cents is None else money(cents)


@register.filter
def percent(ratio):
    return "" if ratio is None else f"{ratio:.0%}"
