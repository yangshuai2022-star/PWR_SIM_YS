import unittest
from gap_loop import missing,choose,gain


def data(n):
    return {'a.c':dict(lines=[1,1],branches=[n,2],conditions=[n,2],gaps=[] if n==2 else [
        dict(line=9,not_covered_true=[0],not_covered_false=[] if n else [0])])}


class Tests(unittest.TestCase):
    def test_rerank(self):
        pool={'a':dict(targets={'a','b'}),'c':dict(targets={'c'})}
        self.assertEqual(choose(pool,set('abc')),'a')
        self.assertEqual(choose(pool,set('c')),'c')
        self.assertIsNone(choose(pool,set('d')))

    def test_signed(self):
        self.assertEqual(gain(data(0),data(1)),['a.c:9:0:false'])
        self.assertEqual(gain(data(1),data(2)),['a.c:9:0:true'])

    def test_reject(self):
        with self.assertRaises(ValueError):
            gain(data(2),data(1))
        a=data(1)
        a['a.c']['conditions'][1]=3
        with self.assertRaises(ValueError):
            gain(data(0),a)
        with self.assertRaises(ValueError):
            missing(a)


if __name__=='__main__':
    unittest.main()
