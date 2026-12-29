from gmssl import sm2, sm3
from gmssl.sm4 import CryptSM4
from gmssl.sm3 import sm3_hash as digest

sm3.sm3_hash(data)  # expect: SM3 | hash | hash |
digest(data)  # expect: SM3 | hash | hash |
obj = sm2.CryptSM2()  # expect: SM2 | | | 128
obj.sign(data, k)  # expect: SM2 | signature | sign | 128
obj.verify(sig, data)  # expect: SM2 | signature | verify | 128
cipher = CryptSM4()  # expect: SM4 | block cipher | | 128
cipher.crypt_cbc(iv, data)  # expect: SM4-CBC | block cipher | | 128
other.sign(data)
