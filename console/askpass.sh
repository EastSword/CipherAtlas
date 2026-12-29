#!/bin/sh
case "$1" in
  *Username*) printf '%s\n' "$CG_LOGIN";;
  *Password*) printf '%s\n' "$CG_PASS";;
  *) exit 1;;
esac
