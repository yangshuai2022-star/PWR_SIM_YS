#!/bin/sh
exec "${SIL_GCC:-gcc}" "$@" -O0 --coverage -fcondition-coverage -fdump-ipa-cgraph -save-temps=obj
