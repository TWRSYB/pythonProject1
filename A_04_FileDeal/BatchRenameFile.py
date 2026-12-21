
from A_03_Common.InputCheck import input_check

if __name__=='__main__':
    root_path = input_check(msg='请输入要执行的目录, 如果是当前目录请输入d:', not_null=True)
